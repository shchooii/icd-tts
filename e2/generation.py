"""Single-request adapter for the 8B E2 decoding and recovery rules."""

import hashlib
import json
import time
from pathlib import Path

from .repeat_audit import category

SEED = 42
TOK = 40960
REPETITION = dict(min_pattern_size=32, max_pattern_size=2048, min_count=3)


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False)


def digest(value):
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def parse_jsonish(text):
    """Accept the full JSON response or the first decodable object/array."""
    try:
        return json.loads(text)
    except ValueError:
        for start in sorted(i for i in (text.find("{"), text.find("[")) if i >= 0):
            try:
                return json.JSONDecoder().raw_decode(text[start:])[0]
            except ValueError:
                pass
        raise


def next_mode(attempts):
    if not attempts:
        return 'greedy'
    last=attempts[-1]
    if last['status']=='ok' or last['decoding']!='greedy':
        return None
    if sum(x['status']=='repetition' for x in attempts)==2:
        return 'sample'
    if last['status']=='repetition':
        return 'greedy'
    # Preserve prior handling of a genuine context limit and deterministic parse failures.
    if last['status'] not in ('parse_error','schema'):
        return None
    sig=lambda x:(x['status'],x.get('output_hash'),x.get('cached_tokens'))
    return None if any(sig(a)==sig(last) for a in attempts[:-1]) else 'greedy'


def sampling_params(mode, schema):
    from vllm import SamplingParams
    from vllm.sampling_params import RepetitionDetectionParams, StructuredOutputsParams

    if mode == "greedy":
        sample = dict(temperature=0.0, seed=SEED)
    elif mode == "sample":
        sample = dict(temperature=0.6, top_p=0.95, top_k=20, seed=SEED)
    else:
        raise ValueError("Unknown decoding mode")
    params = SamplingParams(
        **sample, max_tokens=None, detokenize=False,
        repetition_detection=RepetitionDetectionParams(**REPETITION),
        structured_outputs=StructuredOutputsParams(json=schema),
    )
    assert params.max_tokens is None and getattr(params, "thinking_token_budget", None) is None
    return params


def decode(response, tokenizer):
    """Record the finish cause first. Partial JSON from a stopped loop is never accepted."""
    tokens = list(response.token_ids)
    end = tokenizer.convert_tokens_to_ids("</think>")
    n = len(tokens) - tokens[::-1].index(end) if end in tokens else 0
    shown = tokenizer.decode(
        tokens[n:], skip_special_tokens=True, clean_up_tokenization_spaces=False
    ).strip()
    status = response.finish_reason
    if response.stop_reason == "repetition_detected":
        status = "repetition"
    parsed = None
    extra = {}
    if status == "repetition":
        extra["repeat_audit"] = category(tokens, n, shown)
    if status == "stop":
        try:
            parsed = parse_jsonish(shown)
            if not isinstance(parsed, dict):
                raise ValueError("Object expected")
            status = "ok"
        except (ValueError, TypeError):
            status = "parse_error"
    return dict(
        status=status, finish=response.finish_reason, stop=response.stop_reason,
        output_tokens=len(tokens), thinking_tokens=n or (len(tokens) if status != "ok" else 0),
        output_hash=digest(tokens), parsed=parsed, **extra,
    )


class Engine:
    """Use the pinned 8B settings, with one outstanding request per engine."""

    def __init__(self, model_path):
        from vllm import LLM

        self.path = str(model_path)
        assert read(Path(model_path) / "config.json")["max_position_embeddings"] == TOK
        self.backend = LLM(
            model=self.path, tokenizer=self.path, dtype="bfloat16",
            enforce_eager=True, max_model_len=TOK, enable_prefix_caching=True,
            max_num_seqs=8, max_num_batched_tokens=2048,
            kv_cache_memory_bytes=int(6.125 * 1024**3), seed=SEED,
            generation_config="vllm", gpu_memory_utilization=0.915, disable_log_stats=True,
            structured_outputs_config=dict(
                backend="xgrammar", enable_in_reasoning=False, disable_any_whitespace=True
            ),
            reasoning_parser="qwen3",
        )
        assert self.backend.llm_engine.model_config.max_model_len == TOK
        self.tok = self.backend.get_tokenizer()

    def infer(self, messages, schema, mode):
        ids = list(self.tok.apply_chat_template(
            messages, tokenize=True, add_generation_prompt=True, enable_thinking=True,
            return_dict=False,
        ))
        meta = dict(
            decoding=mode, input_hash=digest([self.path, True, mode, SEED, ids, schema]),
            context=TOK, prompt_len=len(ids),
        )
        if len(ids) >= TOK:
            return dict(
                **meta, input_tokens=0, output_tokens=0, thinking_tokens=0, cached_tokens=0,
                calls=0, seconds=0.0, status="context", parsed=None,
            )
        params = sampling_params(mode, schema)
        engine = self.backend.llm_engine
        assert not engine.has_unfinished_requests()
        start = time.monotonic()
        self.backend.enqueue(
            [dict(prompt_token_ids=ids)], sampling_params=[params], use_tqdm=False,
        )
        finished = []
        while engine.has_unfinished_requests():
            finished.extend(item for item in engine.step() if item.finished)
        out, = finished
        assert list(out.prompt_token_ids) == ids
        answer, = out.outputs
        result = decode(answer, self.tok)
        assert len(ids) + result["output_tokens"] <= TOK
        return dict(
            **meta, **result, calls=1, input_tokens=len(ids),
            cached_tokens=out.num_cached_tokens or 0, seconds=time.monotonic() - start,
        )


def generate(model, messages, schema, folder, totals):
    """Validate before deciding whether to retry. Keep costs of failed calls."""
    from jsonschema import Draft202012Validator

    validator = Draft202012Validator(schema)
    events = []
    while (mode := next_mode(events)) is not None:
        event = model.infer(messages, schema, mode)
        if event["status"] == "ok" and not validator.is_valid(event["parsed"]):
            event = dict(event, status="schema")
        write(folder / f"{len(events)+1}.json", event)
        retry = bool(events)
        failed = event["status"] != "ok"
        totals.update(failed_attempts=int(failed), retries=int(retry))
        for k in ("calls", "input_tokens", "output_tokens", "cached_tokens", "thinking_tokens", "seconds"):
            totals[k] += event[k]
            if retry:
                totals["retry_" + k] += event[k]
            if failed:
                totals["failed_" + k] += event[k]
        events.append(event)
    last = events[-1]
    if last["status"] != "ok":
        totals["unresolved"] += 1
        return [], last["status"]
    return last["parsed"]["findings"], "ok"
