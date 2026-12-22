"""Exact Flat ranking inputs, using the local KREL public assets."""
import hashlib
import json
import time
from collections import Counter
from prompts.e2.render import RETRIEVAL


def chunks(values, size):
    for start in range(0, len(values), size):
        yield values[start:start + size]


VECTOR = 'e5673c0548c77f67bb098f4bdd1089acff1e0cd09e86557ee3ce7e6275d1fe08'
CORPUS = 'd72527d8617994b4c15bfebf8ceaf087c4cec6e767112fa106c4adbac36714b1'
TITLES = 'a956e09335dffee75db334dc8be502e7a0d53dc51bad5458ac489cd07a33dba1'
SAVE_K = 100


def _index(book, stream):
    """Read exactly the first corpus row per raw identifier, in encoder order."""
    names, seen, eligible, replacements = [], set(), [], []
    for line in stream:
        if not line.strip():
            continue
        row = json.loads(line)
        code = row['metadata']['code']
        if code in seen:
            continue
        seen.add(code)
        key = code.replace('.', '').upper()
        pos = len(names)
        names.append(key)
        if key in book:
            eligible.append(pos)
            source = row.get('page_content') or row.get('description') or code
            if source != book[key]:
                replacements.append(pos)
    if len(eligible) != len(book) or {names[i] for i in eligible} != set(book):
        raise ValueError('title_matrix_alignment')
    return names, eligible, replacements


def catalog(assets):
    data = assets / "upstream" / "data"
    titles = data / "icd_codes" / "icd10cm_codes_2022.txt"
    corpus = data / "icd_rag_corpus_augmented.jsonl"
    vectors = assets / "icd_embeddings_qwen3_disease_augmented.npy"
    for path, check in ((titles, TITLES), (corpus, CORPUS), (vectors, VECTOR)):
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != check:
                raise ValueError("Different reference asset: " + path.name)
    book = dict(line.strip().split(None, 1) for line in titles.read_text(encoding="utf8").splitlines() if line.strip())
    with corpus.open(encoding="utf-8") as stream:
        names, eligible, replacements = _index(book, stream)
    assert (len(book), len(names), len(replacements)) == (72750, 95808, 4698)
    return vectors, book, names, eligible, replacements


class Flat:
    def __init__(self, model_path, lookup):
        import torch
        import numpy as np
        from transformers import AutoTokenizer, AutoModel
        self.torch = torch
        if torch.cuda.device_count() != 1:
            raise RuntimeError("Select exactly one GPU")
        self.device = torch.device("cuda")
        path, self.book, self.names, eligible, self.replacements = lookup
        self.tokenizer = AutoTokenizer.from_pretrained(model_path, padding_side="left", local_files_only=True)
        self.model = AutoModel.from_pretrained(model_path, device_map="auto",
                                               torch_dtype=torch.float16, local_files_only=True)
        self.model.eval()
        self.model.config.use_cache = False
        self.window = self.model.config.max_position_embeddings
        data = torch.as_tensor(np.load(path, allow_pickle=False)).to(self.device).to(torch.float16)
        self.all_embs = torch.nn.functional.normalize(data, p=2, dim=1)
        assert len(self.all_embs) == len(self.names) and self.model.dtype == torch.float16
        self.valid = torch.tensor(eligible, device=self.device)
        torch.cuda.synchronize()

    def encode(self, texts):
        torch, r = self.torch, self
        prompts = [RETRIEVAL.format(query=s) for s in texts]
        b = r.tokenizer(prompts, padding=len(prompts) > 1, truncation=False, return_tensors='pt').to(r.device)
        n = int(b['input_ids'].shape[-1])
        if n > self.window:
            raise RuntimeError('embedding_context_exceeded')
        with torch.inference_mode():
            vectors = r.model(**b, use_cache=False).last_hidden_state[:, -1]
            vectors = torch.nn.functional.normalize(vectors, p=2, dim=1)
            if not torch.isfinite(vectors).all().item():
                raise ValueError('nonfinite_embedding')
        return vectors, b['attention_mask'].sum(dim=-1).tolist(), n * len(texts)

    def build_titles(self):
        torch, matrix = self.torch, self.all_embs
        start = time.monotonic()
        cost = Counter(title_encodes=0, title_embedding_batches=0, title_input_tokens=0,
                       title_padded_tokens=0, title_max_input=0,
                       reused_vectors=len(self.book) - len(self.replacements))
        for pos in chunks(self.replacements, 16):
            vectors, lengths, padded = self.encode([self.book[self.names[i]] for i in pos])
            matrix[pos] = torch.nn.functional.normalize(vectors.float().to(torch.float16), p=2, dim=1)
            cost.update(title_encodes=len(pos), title_embedding_batches=1,
                        title_input_tokens=sum(lengths), title_padded_tokens=padded)
            cost['title_max_input'] = max(cost['title_max_input'], max(lengths))
        if not all(torch.isfinite(matrix[part]).all().item() for part in self.valid.split(4096)):
            raise ValueError('nonfinite_title_matrix')
        torch.cuda.synchronize()
        cost['title_seconds'] = time.monotonic() - start
        return cost

    def rank(self, search, cost):
        torch = self.torch
        start = time.monotonic()
        vector, lengths, _ = self.encode([" ".join(search.split())])
        torch.cuda.synchronize()
        now = time.monotonic()
        with torch.inference_mode():
            scores = (vector @ self.all_embs.T)[0]
            if not torch.isfinite(scores).all().item():
                raise ValueError('nonfinite_similarity')
            order = torch.argsort(scores[self.valid], descending=True, stable=True)[:SAVE_K]
            codes = [self.names[i] for i in self.valid[order].tolist()]
        cost.update(embedding_calls=1, embedding_tokens=lengths[0], embedding_seconds=now - start,
                    flat_lookups=1, rank_title_seconds=time.monotonic() - now)
        cost['max_query_tokens'] = max(cost['max_query_tokens'], lengths[0])
        if len(codes) != SAVE_K or len(set(codes)) != SAVE_K or any(k not in self.book for k in codes):
            raise ValueError('invalid_title_rank')
        return codes
