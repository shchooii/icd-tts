# ICD-TTS · E2 추출, Flat 검색과 ICD-10-CM MCP

원문을 번호가 있는 entry로 나누고 구역별 소견을 추출한 뒤 근거를 확인해 질문과 검색어를 만듭니다. 질문 생성에서 멈추거나 FY2022 Flat 검색으로 Top-100과 Top-10을 저장할 수 있습니다. E2 실행에는 B1 판정이나 MCP 호출이 포함되지 않습니다.

[ICD-10-CM MCP 실행 안내](icd_mcp/README.md)에서 FY2022 공식 자료 준비, 탐색 도구 10개, 후보 검증 도구 7개, 문서 단위 에이전트와 가상 입력 테스트를 확인할 수 있습니다.

[문서 단위 검증 v4](icd_mcp/v4/README.md)는 다른 질문의 인용문과 코드 관계를 대조합니다. [KREL Top-50 검증 요청문](icd_mcp/KREL_REQUEST.md)에 저장 후보를 연결하는 절차가 있습니다.

## 먼저 가상 문서 한 건으로 확인하기

저장소 루트에서 Python 3.10 이상으로 실행합니다. 두 명령은 표준 라이브러리만 사용하며 GPU, 네트워크, 임상 자료가 필요 없습니다.

```bash
python3 -m e2.example
python3 -m unittest discover -s tests -v
```

[가상 원문](examples/synthetic/note.txt)과 [직접 작성한 묶음별 소견](examples/synthetic/findings.json)을 읽어 [기대 출력](examples/synthetic/expected.json)과 비교합니다. 기대 출력은 entry, 요청 묶음, 질문, 근거, 검색어, 교정 기록과 집계를 포함합니다. 모델의 생성 결과는 고정하지 않습니다.

```text
Synthetic example OK
12 entries, 6 requests, 4 questions, 5 searches
Q1 s_0002 -> nausea
Q2 s_0004, s_0010, s_0011 -> asthma
Q3 s_0007 -> personal history of eczema | eczema
Q4 s_0005 -> hypertension
```

- Q1은 일부러 잘못 지정한 첫 근거를 `s_0003`에서 `s_0002`로 교정합니다.
- Q2는 대소문자와 문장부호가 다른 세 검색어를 하나로 합치면서 근거 세 곳을 보존합니다.
- Q3은 해소된 질환의 이력과 원래 질환명을 각각 검색합니다.
- Q4는 누락된 과거력 `HTN`에서 자동 생성합니다. 부정된 소견과 가족에 관한 소견은 다시 추가하지 않습니다.
- 가족력 `s_0009`는 추출에서 건너뜁니다. 다음 구역은 원래 번호 `s_0010`으로 시작합니다.

## 8B 실행에 사용한 모듈

`60bfdf9`의 프롬프트, 출력 스키마와 검색 템플릿을 그대로 읽습니다. 8B 실행에서 사용한 분할·정렬 함수, 질문 생성기와 재시도 결정 함수를 가져왔습니다. 다른 서버에서 실행하도록 모듈 가져오기, 파일 경로, 단일 요청 엔진 연결과 결과 저장을 정리했습니다.

| 파일 | 주요 함수와 역할 |
| --- | --- |
| [align.py](e2/align.py) | `segments`, `SECTION`, `match`, `coverage`, `clean_entity`로 원문 분할, 구역 분류, 근거 정렬, 과거력 표현 정리 |
| [pipeline.py](e2/pipeline.py) | `prepare`로 ID 생성, `requests`로 E2 입력 조립, `plan_document`로 v2b ON과 문서별 검색 키 연결 |
| [questions.py](e2/questions.py) | `one_document`, `correct_primary`, `terms`, `interleave`로 질문 생성, 제외, 병합, PMH 보완과 이중 검색 |
| [generation.py](e2/generation.py) | vLLM 반복 감지, Thinking 출력 분리, JSON 검증, `next_mode` 재시도와 비용 기록 |
| [repeat_audit.py](e2/repeat_audit.py) | vLLM이 반복으로 중단한 응답의 주기와 발생 단계 확인 |
| [flat.py](e2/flat.py) | 공식 표제와 기존 벡터 정렬, 질의 임베딩, Top-100 검색 |
| [run.py](e2/run.py) | 격리 서버용 실행 진입점. 스스로 모델이나 데이터를 내려받지 않습니다. |

| 파일 | 쓰는 곳 |
| --- | --- |
| [extract_v2b.txt](prompts/e2/extract_v2b.txt) | Qwen3-8B Thinking의 system 메시지 원문. E0와 E2에서 같은 문구를 사용합니다. |
| [extract_e2.schema.template.json](prompts/e2/extract_e2.schema.template.json) | E2 출력 스키마. 각 호출의 원래 entry ID 목록으로 `sources.items.enum`을 교체합니다. |
| [retrieval_qwen3.txt](prompts/e2/retrieval_qwen3.txt) | Qwen3-Embedding-8B 입력 형식. `{query}`에 정리한 검색어를 넣습니다. |
| [render.py](prompts/e2/render.py) | 표준 라이브러리로 메시지와 동적 스키마를 만들고 검색어와 순위를 병합합니다. |

## 원문에서 질문까지

```python
import json
from e2 import prepare, requests, plan_document
from e2.example import EXAMPLE

text = (EXAMPLE / "note.txt").read_text(encoding="utf-8")
entries = prepare(text)
jobs = list(requests(text))  # 각 원소는 (group, messages, schema)
replies = json.loads((EXAMPLE / "findings.json").read_text(encoding="utf-8"))
findings = [item for reply in replies for item in reply["findings"]]
questions, audit, search_keys = plan_document(text, findings)
assert questions["Q4"]["search"] == "hypertension"
assert audit["queries"]["Q1"]["sources"] == ["s_0002"]
```

### 문서 분할과 구역 분류

1. 원문을 줄 단위로 읽어 헤더와 빈 줄에서 현재 블록을 닫습니다. 헤더는 줄 전체가 `HEADER` 형식에 맞아야 합니다. 소문자와 단일 공백으로 정규화한 뒤 `SECTION`에서 찾고, 첫 헤더 앞과 미등록 헤더 아래는 `Other`로 둡니다.
2. 목록 기호, 이전 줄의 종결부호, 새 항목의 형태와 이어지는 표현을 보고 강제 줄바꿈을 합칩니다. PMH·PSH는 목록 블록을 유지합니다. 나머지는 문장 경계와 약어 예외를 적용합니다. 원문에서 시작과 끝 위치로 잘라 내부 줄바꿈까지 보존합니다.
3. 필터 전에 문서 전체에 `s_0001`부터 ID를 부여합니다. 각 entry는 `section_metadata`와 `text`를 갖습니다.
4. PMH·PSH·SH는 history로 합칩니다. HPI, Hospital course, Discharge diagnoses, Medications, Other는 각각 별도 묶음입니다. FH, Physical exam, Review of systems, Allergies, Labs and imaging은 건너뜁니다. 묶음은 처음 등장한 순서로 처리하고 묶음 안에서는 원문 순서대로 80개씩 나눕니다.
5. E0와 동일한 system 문구를 쓰고, user에는 `{"entries":{...}}`를 구분자 공백 없이 직렬화합니다. `render.py`가 스키마의 `__ENTRY_IDS__` 배열을 해당 호출의 ID 목록으로 교체합니다. E2는 빈 `findings`를 허용합니다. 출력은 묶음 순서대로 합칩니다.

### 근거 대조와 질문 생성

- 네 가지 유형을 유지하고 `absent`·`not_patient`는 제외합니다. 제외한 항목의 근거는 PMH 보완으로 돌아오지 않도록 처리합니다.
- 첫 근거가 `concept`의 영문·숫자 토큰을 얼마나 포함하는지 중복 횟수까지 반영해 계산합니다. 60% 이상이면 그대로 유지합니다. 미달하면 문서에서 표현을 다시 찾고, 제한된 오타 교정과 근거 재정렬 뒤에도 기준 미달이면 제외합니다.
- `search`의 대소문자를 접고 영문·숫자 토큰열이 같으면 첫 질문을 유지합니다. 근거는 등장 순서대로 중복을 제거해 최대 세 곳까지 연결합니다. 별도 감사 정보에는 병합된 항목의 출처도 남깁니다.
- 인용되지 않은 PMH 항목만 자동 보완합니다. 빈 항목, 제외 패턴, 이미 질문이 있는 개념을 건너뜁니다. 보완 항목에는 정리한 표현과 기존 약어 사전을 사용합니다. 정상적인 빈 추출과 문맥 초과를 구별하고, 문맥 초과 문서는 빈 후보로 유지합니다.

### 반복 출력과 복구

- Qwen3-8B Thinking, BF16, 문맥 40,960, seed 42, greedy, `max_tokens=None`, 엔진당 활성 요청 한 개를 사용합니다. 원문이나 검색어를 자르지 않습니다.
- vLLM의 `RepetitionDetectionParams`가 출력 끝에서 길이 32~2,048토큰의 패턴이 3회 연속 반복되는지 감지합니다. 반복 중단 답변은 부분 JSON이 있어도 채택하지 않습니다. `repeat_audit`는 중단 후의 진단용입니다.
- 첫 반복 후 동일 greedy로 재시도합니다. 두 번째 반복 후 temperature 0.6, top_p 0.95, top_k 20, seed 42로 한 번 복구합니다. 이 복구가 실패하면 미해결로 남깁니다.
- 파싱·스키마 오류는 상태, 출력 해시와 캐시 토큰 수의 조합이 이전과 같아지면 중단합니다. 입력 문맥 한계와 출력 길이 초과를 따로 기록합니다.

## 격리 서버에서 실행

[GPU 의존 버전](requirements-gpu.txt)은 기존 Python 3.11 환경 기준입니다. 해당 CUDA 빌드와 로컬 모델을 준비합니다. `models` 아래에는 `Qwen3-8B/<revision>`과 `Qwen3-Embedding-8B/<revision>` 폴더가 있어야 합니다. 입력은 `text` 열이 있는 정답 없는 UTF-8 CSV이며 행 순서를 유지합니다. 아래 경로는 예시입니다. 결과 디렉터리는 매번 새로 만들며 원문과 결과는 저장소 밖에 둡니다.

```bash
export CUDA_VISIBLE_DEVICES=1 CUDA_DEVICE_ORDER=PCI_BUS_ID PYTHONHASHSEED=0
export OMP_NUM_THREADS=3 OPENBLAS_NUM_THREADS=2
NOTES=/data/notes.csv
MODELS=/data/models
ASSETS=/data/krel-assets

# 질문 생성까지만 실행합니다. 임베딩 모델과 검색 자산은 필요 없습니다.
python3 -m e2.run --notes "$NOTES" --models "$MODELS" \
  --questions-only --out /data/runs/e2-questions

# 같은 입력과 추출 결과로 Flat 검색을 이어서 실행합니다.
python3 -m e2.run --notes "$NOTES" --models "$MODELS" --assets "$ASSETS" \
  --extraction /data/runs/e2-questions/extraction.json --out /data/runs/e2-flat
```

두 단계를 한 번에 실행하려면 두 번째 명령에서 `--extraction`과 그 경로를 생략합니다. 각 명령에 `--check`를 추가하면 모델 호출 없이 설치 버전, 자산, 입력 그룹 수를 점검합니다. 질문 생성까지는 `extraction.json`, `questions.json`, `usage.json`을 남깁니다. 검색까지 실행하면 `arms.json`, `ranks.json`, `top100.json`, `top10.json`을 추가합니다. 재사용한 추출의 비용은 이전 실행분입니다. 원문과 개별 결과, `events/`는 격리 서버에만 보관합니다.

## Flat 검색

1. 묶음 순서대로 추출 결과를 모읍니다. 기존 v2b ON에서 근거 대조, `absent`·`not_patient` 제거, 동일 검색어 병합, 빠진 PMH 항목 자동 보완을 적용합니다. 네 가지 소견 유형을 모두 유지합니다.
2. 모델이 작성한 `search`에 `search_terms(search, state)`를 적용합니다. `resolved`이며 정확히 `personal history of `로 시작하고 뒤에 단어가 있으면 원래 검색어와 접두어를 뺀 검색어를 차례로 사용합니다. 문서 내 완전히 같은 문자열의 임베딩은 재사용합니다.
3. 각 검색어에 `retrieval_prompt(term)`을 적용해 임베딩합니다. 이 단계는 추가 생성형 LLM을 호출하지 않습니다. Qwen3-Embedding-8B, FP16, 왼쪽 패딩, 마지막 토큰 풀링, L2 정규화를 사용합니다.
4. FY2022 공식 표제 72,750개를 대상으로 내적을 계산합니다. KREL 원본 코퍼스의 첫 코드 등장 순서를 유지하고 유효 코드만 대상으로 점수 내림차순 안정 정렬을 적용합니다. 재순위화는 하지 않습니다.
5. 한 개 또는 두 개의 상위 100개 목록을 `top100 = merge_top100(rankings)`로 병합합니다. 원래 검색어의 1위, 두 번째 검색어의 1위, 각 2위 순으로 중복을 제거합니다. `top10 = top100[:10]`을 후속 판정용으로 보관합니다.

## 기준 자산

| 종류 | 기준 |
| --- | --- |
| 추출 모델 | `Qwen/Qwen3-8B` · `b968826d9c46dd6066d109eabc6255188de91218` |
| 임베딩 모델 | `Qwen/Qwen3-Embedding-8B` · `1d8ad4ca9b3dd8059ad90a75d4983776a23d44af` |
| 코드명 | `icd10cm_codes_2022.txt` |
| 코드 순서 | `icd_rag_corpus_augmented.jsonl` |
| 기존 벡터 | `icd_embeddings_qwen3_disease_augmented.npy` |

기준 검색에서는 공식 장문명과 일치하는 68,052개의 벡터를 재사용하고, 다른 4,698개는 공식 장문명을 `RETRIEVAL.format(query=title)`로 감싸 16개씩 다시 인코딩했습니다. 전체 표제를 새로 인코딩하면 기준 순위와 달라질 수 있습니다.

검색 자산의 상대 경로는 다음과 같습니다. `flat.py`가 기준 파일의 SHA-256과 코드 순서를 확인합니다.

```text
icd_embeddings_qwen3_disease_augmented.npy
upstream/data/icd_codes/icd10cm_codes_2022.txt
upstream/data/icd_rag_corpus_augmented.jsonl
```
