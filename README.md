# E2 추출과 Flat 검색 프롬프트

한 입원 기록의 구역별 소견과 검색어를 추출하고 질의별 ICD-10-CM FY2022 후보를 검색하는 데 쓰는 파일입니다. 범위는 Top-100 저장과 Top-10 후보 준비까지입니다. B1 판정과 MCP 조회는 포함하지 않습니다.

| 파일 | 쓰는 곳 |
| --- | --- |
| [extract_v2b.txt](prompts/e2/extract_v2b.txt) | Qwen3-8B Thinking의 system 메시지 원문. E0와 E2에서 같은 문구를 사용합니다. |
| [extract_e2.schema.template.json](prompts/e2/extract_e2.schema.template.json) | E2 출력 스키마. 각 호출의 원래 entry ID 목록으로 `sources.items.enum`을 교체합니다. |
| [retrieval_qwen3.txt](prompts/e2/retrieval_qwen3.txt) | Qwen3-Embedding-8B 입력 형식. `{query}`에 정리한 검색어를 넣습니다. |
| [render.py](prompts/e2/render.py) | 표준 라이브러리로 메시지와 동적 스키마를 만들고 검색어와 순위를 병합합니다. |

## 다른 서버에서 사용하기

기존 서버의 문서 분할기, v2b ON 질문 생성기, 모델과 검색 자산이 필요합니다. 이 저장소는 프롬프트와 조립 함수만 제공합니다. 원문과 실행 결과는 격리한 서버의 저장소 밖에 두세요.

저장소 루트에서 아래 예시로 입력 형식을 점검할 수 있습니다. 예시 문장은 가상 입력이며 모델을 호출하지 않습니다.

```python
from prompts.e2.render import e2_requests, retrieval_prompt, search_terms, merge_top100

entries = {
    "s_0004": {"section_metadata": "HPI", "text": "Example entry."},
    "s_0082": {"section_metadata": "HPI", "text": "Another example."},
}
group, messages, schema = next(e2_requests(entries))
assert group == "hpi"
fields = schema["properties"]["findings"]["items"]["properties"]
assert fields["sources"]["items"]["enum"] == ["s_0004", "s_0082"]
assert retrieval_prompt("example").endswith("Query: example")
assert search_terms("personal history of example", "resolved") == [
    "personal history of example", "example"
]
assert merge_top100([["A", "B"], ["A", "C"]]) == ["A", "B", "C"]
```

### 1. E2 입력과 추출

- 원문 전체에서 먼저 entry를 나누고 `s_0001`부터 번호를 부여합니다. 기존 분할기의 `section_metadata`, 원문 `text`를 문서 순서로 전달합니다.
- `for group, messages, schema in e2_requests(entries):`로 모든 묶음을 처리합니다. 첫 등장 순서대로 묶고 각 묶음을 최대 80개 entry씩 나눕니다. 번호를 다시 매기지 않습니다.
- 병력(PMH·PSH·SH), 현병력(HPI), 입원 경과(Hospital course), 퇴원 진단(Discharge diagnoses), 약물(Medications), 기타(Other)를 각각 처리합니다. FH, Physical exam, Review of systems, Allergies, Labs and imaging은 건너뜁니다.
- system은 추출 원문, user는 공백 없는 JSON 직렬화 `{"entries":{...}}`입니다. `__ENTRY_IDS__`는 자리표시자입니다. `render.py`가 배열 전체를 해당 호출에 들어간 ID들로 교체합니다. E2는 빈 `findings`도 허용합니다.
- Qwen3-8B Thinking, BF16, 문맥 40,960, greedy, seed 42, `max_tokens=None`, 엔진당 활성 요청 1개를 사용합니다. 채팅 템플릿에서 `enable_thinking=True`, `add_generation_prompt=True`를 설정하고 호출별 JSON 스키마를 적용합니다. 입력은 자르지 않습니다.
- 기존 복구 절차를 유지합니다. 반복 출력은 동일 greedy로 재시도하고 두 번째 반복 시 temperature 0.6, top_p 0.95, top_k 20, seed 42로 복구합니다. 길이 초과, 반복, 파싱·스키마 오류는 분리해서 기록합니다.

### 2. v2b ON과 Flat 검색

1. 묶음 순서대로 추출 결과를 모읍니다. 기존 v2b ON에서 근거 대조, `absent`·`not_patient` 제거, 동일 검색어 병합, 빠진 PMH 항목 자동 보완을 적용합니다. 네 가지 소견 유형을 모두 유지합니다.
2. 모델이 작성한 `search`에 `search_terms(search, state)`를 적용합니다. `resolved`이며 정확히 `personal history of `로 시작하고 뒤에 단어가 있으면 원래 검색어와 접두어를 뺀 검색어를 차례로 사용합니다. 문서 내 완전히 같은 문자열의 임베딩은 재사용합니다.
3. 각 검색어에 `retrieval_prompt(term)`을 적용해 임베딩합니다. 이 단계는 추가 생성형 LLM을 호출하지 않습니다. Qwen3-Embedding-8B, FP16, 왼쪽 패딩, 마지막 토큰 풀링, L2 정규화를 사용합니다.
4. FY2022 공식 표제 72,750개를 대상으로 내적을 계산합니다. KREL 원본 코퍼스의 첫 코드 등장 순서를 유지하고 유효 코드만 대상으로 점수 내림차순 안정 정렬을 적용합니다. 재순위화는 하지 않습니다.
5. 한 개 또는 두 개의 상위 100개 목록을 `top100 = merge_top100(rankings)`로 병합합니다. 원래 검색어의 1위, 두 번째 검색어의 1위, 각 2위 순으로 중복을 제거합니다. `top10 = top100[:10]`을 후속 판정용으로 보관합니다.

### 3. 기준 자산

| 종류 | 기준 |
| --- | --- |
| 추출 모델 | `Qwen/Qwen3-8B` · `b968826d9c46dd6066d109eabc6255188de91218` |
| 임베딩 모델 | `Qwen/Qwen3-Embedding-8B` · `1d8ad4ca9b3dd8059ad90a75d4983776a23d44af` |
| 코드명 | `icd10cm_codes_2022.txt` |
| 코드 순서 | `icd_rag_corpus_augmented.jsonl` |
| 기존 벡터 | `icd_embeddings_qwen3_disease_augmented.npy` |

기준 검색에서는 공식 장문명과 일치하는 68,052개의 벡터를 재사용하고, 다른 4,698개는 공식 장문명을 `RETRIEVAL.format(query=title)`로 감싸 16개씩 다시 인코딩했습니다. 전체 표제를 새로 인코딩하면 기준 순위와 달라질 수 있습니다.
