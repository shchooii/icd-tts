# FY2022 MCP v4 문서 단위 검증

v4는 한 입원 문서의 **모든 질문과 인용문**을 함께 대조한다. 원문 전체를 따로 불러오지 않는다. 다른 질문에서 같은 질환의 근거나 함께 검토할 코드가 보이면 출처를 표시한다. 최종 판정은 각 질문에 원래 배정된 후보에만 내린다.

## 실행 순서

저장소 루트에서 [공식 자료 준비](../README.md#공식-자료-준비)를 마치고 `FY2022`에 원본 폴더를 지정한다. Python 3.11을 사용한다.

```bash
python -m icd_mcp.v4.smoke --assets "$FY2022" --stdio
python -m icd_mcp.v4.run prepare --profile krel --assets "$FY2022" \
  --input examples/mcp/v4.json --output .local-run/v4-example-plan
```

첫 명령은 가상 인용문을 사용하여 7개 상세 도구, 통합 조회, 질문 간 관계, 후보 50개 보존, 빈 제출과 스키마 오류 복구를 확인한다. 판정 응답은 테스트 코드가 만든다. 두 번째 명령은 [가상 문서](../../examples/mcp/v4.json) 한 건의 후보 8개를 두 묶음으로 구성한다. 둘 다 GPU를 쓰지 않는다.

### 입력

실험 데이터는 가상 예시와 같은 객체 하나 또는 문서 객체 배열로 준비한다. 한 문서의 질문을 여러 문서로 나눠 넣지 않는다. 원래 ID에 구분 문자가 있으면 문서 안에서 `Q1` 형태로 대응시키고 매핑은 서버 내부에 남긴다.

| 필드 | 의미 |
| --- | --- |
| `doc` | 서버 내부의 고유 문서 ID. 모든 질문의 문서 ID와 같아야 한다. |
| `pool` | KREL에서 저장한 문서별 고유 후보를 원래 순서로 읽은 배열. 점 표기를 정규화하고 질문별 후보 합집합과 대조한다. |
| `questions` | 문서 전체의 원래 질문 배열. 각 항목에 `doc`, `q`, `concept`, `search`, `quotes`, `section`, `codes`를 넣는다. `quotes`에는 원문 인용 문자열을 넣는다. |
| `question`, `entity` | 판정 모델이 본 질의와 개념. E2는 원래 값을 보존한다. KREL에서 두 필드를 생략하면 저장된 `search`와 `concept`을 각각 쓴다. |
| `codes` | 해당 질문에서 출처를 확인한 후보 배열. 같은 코드가 여러 질문에 실제로 연결됐다면 그 관계를 유지한다. |
| `panels` | 한 번에 판정할 질문 ID 배열들의 목록. 순서대로 모든 판정 질문을 정확히 한 번씩 포함한다. 모델 호출을 나눠도 참조 범위는 문서 전체다. |

- `--profile e2`는 기존 B1의 질문, entity, 구역, 인용, 질문당 후보 10개와 묶음 경계를 유지한다. `pool`은 생략할 수 있다. [프롬프트](prompt.txt)와 [참조 범례](legend.txt)는 실행에 사용한 원문이다.
- `--profile krel`은 `pool`을 필수로 받는다. 프롬프트에서 후보 수를 10개로 고정한 두 표현만 가변 길이로 바꾼다. 문서 Top-50을 질문별로 복제하거나 후보를 새로 선택하지 않는다. 출처가 있는 질문에 후보가 없으면 `codes: []`로 두고 다른 질문의 근거로만 쓴다. `panels`를 생략하면 후보가 있는 모든 질문을 한 번에 판정한다.
- 문서 전체가 비었다면 `{"doc":"empty","pool":[],"questions":[]}`로 전달한다. 도구와 모델 호출을 생략하고 문서와 빈 제출을 유지한다. 누락된 출처, 판본이 다른 코드와 비어 있는 원문을 임의로 보완하지 않는다.

### 실행과 집계

GPU 실행은 [8B 환경](../../requirements-gpu.txt)을 쓴다. 다음은 로컬 파일을 사용하는 예시다. 입력 준비와 판정 출력은 매번 새 폴더를 지정한다.

```bash
umask 077
export PYTHONHASHSEED=0
python -m icd_mcp.v4.run prepare --profile krel --assets "$FY2022" \
  --tokenizer "$QWEN3_8B/tokenizer.json" --input "$PRIVATE/documents.json" \
  --output "$PRIVATE/plan"
CUDA_VISIBLE_DEVICES=1 python -m icd_mcp.v4.run grade \
  --model "$QWEN3_8B" --plan "$PRIVATE/plan" --output "$PRIVATE/graded"
python -m icd_mcp.v4.score --results "$PRIVATE/graded" \
  --baseline "$PRIVATE/baseline.json" --gold "$PRIVATE/gold.json" \
  --split "$PRIVATE/split.json"
```

1. `prepare`가 FY2022의 모든 결과 페이지와 상세 지시를 읽는다. 호스트는 후보가 있는 질문마다 `verification_context`를 한 번 호출한다. 다른 질문은 개념·구역·인용으로 제공하고, 판정할 질문에만 후보 표와 `mcp_fy2022`를 연결한다. 순서와 전체 후보 수를 대조하고 `plans.json`과 검증용 해시를 저장한다. `--tokenizer`를 주면 실제 입력 길이를 미리 센다. `at_context_limit`이 있으면 판정 전에 질문 묶음을 분리하고 모든 인용과 후보를 유지한다.
2. `grade`는 입력 해시를 확인하고 [기존 추론 엔진](../../e2/generation.py)을 사용한다. Qwen3-8B Thinking, 시드 42, 문맥 40,960, `max_tokens=None`, 엔진당 한 요청을 유지한다. 반복과 파싱·스키마 오류에 대한 기존 복구 절차를 적용한다. 미해결 묶음은 빈 선택으로 남긴다. `Y`의 문서별 합집합만 제출한다. `requests`는 제안으로만 기록한다. 생성 결과, 시도별 비용, `results.json`과 검증용 해시는 격리 서버에 남긴다.
3. `score`는 판정 결과와 해시를 대조한 후 정답을 읽는다. 기준 제출과 정답은 각각 문서 ID에서 코드 배열로 가는 JSON 객체다. 선택 사항인 `--split`은 집단명에서 문서 ID 배열로 가는 객체이며 전체 문서를 중복 없이 나눈다. `--comparisons`는 추가 기준명별 제출 객체, `--targets`는 회복을 추적할 기준 오답 집단별 문서·정답 코드 객체다. 문서 쌍을 유지해 시드 42로 10,000회 복원 추출한다. 성능과 구간은 퍼센트, 차이는 퍼센트포인트로 낸다.

### MCP 서버만 연결하기

```bash
python -m icd_mcp.v4.server --assets "$FY2022" \
  --profile krel --document examples/mcp/questions.json
```

표준입출력 서버는 질문 배열 한 문서를 받는다. [예시](../../examples/mcp/questions.json)처럼 `query_id`에 사용할 `q`를 각 질문에 지정한다. 문서 `pool` 검증과 모델 입력 구성은 위의 `prepare`가 담당한다.

| 도구 | 확인하는 내용 |
| --- | --- |
| `index`, `check` | 색인 주용어의 기본 코드와 조건부 경로, 공식 표제·포함어, 인용 위치와 부정·과거력 단서 |
| `hierarchy`, `compare_codes` | 같은 범주에서 갈라진 위치, 다른 질문의 대안과 문구별 차이 |
| `read_rule`, `check_dependencies` | Excludes1·Excludes2, Code First·Code Also·Use Additional Code의 방향과 양쪽 후보의 근거 |
| `guideline` | 검증한 453개 절에서 찾은 문장·출처와 일부 지침의 조건 및 예외 검토 |
| `verification_context` | 위 7개 결과를 질문 하나에 묶어 반환. `automatic_action=false`를 유지한다. |

[조건 검토 코드](policy.py)는 구체성, 포함·배제, 기본값, 추가 코드, 좌우, 당뇨 유형과 인슐린 사용 기간, 고혈압과 심장·신장 질환의 관계에 대한 제한된 단서를 제공한다. 참조에 등장한 코드는 자동 제출하지 않는다. 호스트 선조회와 모델이 제안한 조회를 따로 집계한다. 이 조건은 근거 범위와 판정 지시가 함께 바뀌며 개별 도구의 효과를 분리해 측정하지 않는다.
