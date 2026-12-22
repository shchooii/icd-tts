# FY2022 ICD-10-CM MCP

이 저장소에 있는 서버는 로컬 FY2022 공식 자료를 조회한다. 환자별 후보와 근거는 호출하는 쪽에서 제공한다. 각 서버의 도구 이름이 일부 같으므로 서버별 입력 형식을 구분한다.

| 목적 | 모듈 | 범위 |
| --- | --- | --- |
| [문서 단위 검증 v4](v4/README.md) | `icd_mcp.v4.server` | 7개 상세 도구와 통합 조회. 같은 문서의 다른 질문과 지시·배제 관계를 함께 확인한다. |
| 코드 발견과 검토 | `icd_mcp.server` | 10개 도구. 색인, 제목, 계층에서 반환한 유효 코드를 후보에 추가할 수 있다. |
| 후보 고정 검증 | `icd_mcp.verify.verify_server` | 7개 도구. 한 문서에 미리 묶은 질문별 후보와 인용만 사용한다. |
| E2 근거 묶음 | `icd_mcp.verify.context_tool` | 7개 도구의 페이지와 상세 규칙을 먼저 수집하고 `verification_context` 한 개로 제공한다. |
| 기존 참조 블록 비교 | `icd_mcp.blocks.serve` | 6개 도구. 원래의 블록 길이, 반환 개수, `truncated` 표시와 검증 프롬프트를 보존한다. |

[다른 서버에서 KREL Verify를 교체하는 실험 요청문](KREL_REQUEST.md)은 저장본을 연결할 때 쓸 비교 계획이다.

## 공식 자료 준비

저장소 루트에서 Python 3.11, SQLite FTS5, Poppler의 `pdftotext`를 사용한다. 모델을 실행할 필요 없이 도구를 검사할 수 있다.

```bash
python3.11 -m venv .local-run/mcp-env
source .local-run/mcp-env/bin/activate
python -m pip install -r requirements-mcp.txt
export FY2022="$PWD/.local-run/fy2022"
# 이미 공식 파일이 있다면 FY2022를 그 폴더로 지정하고 아래 다운로드 명령을 생략한다.
python -m icd_mcp.assets --assets "$FY2022" --fetch
python -m icd_mcp.assets --assets "$FY2022"
python -m icd_mcp.guides --assets "$FY2022"
python -m icd_mcp.smoke --assets "$FY2022"
python -m icd_mcp.verify.smoke --assets "$FY2022"
```

- [원본 파일명과 SHA-256](fy2022.json)은 FY2022 4월 갱신판의 XML 5개, order 파일, 지침 PDF에 해당한다. `--fetch`를 지정할 때만 CDC에서 누락 파일을 받는다. 해시가 다른 파일을 덮어쓰지 않는다. 격리 서버에서는 검증한 원본 파일을 로컬로 준비한다.
- [지침 생성기](guides.py)는 쓰기 가능한 자료 폴더에 `guide.json`과 `guide_v2.json`을 만든다. 기존 탐색용은 449개 중 경계가 명확한 434개 절을 쓴다. 이후 검증용은 453개 절과 제목 전용 표시를 담는다. 모두 기존 저장본의 해시와 대조한다. 서버만 실행하면 캐시가 없을 때 메모리에서 만든다.
- [가상 예시](../examples/mcp/)로 도구 조회, 문서 격리, 재사용, 잘못된 인자, 50개 후보 보존, 에이전트 병합을 검사한다. 에이전트 검사에는 미리 작성한 가상 모델 응답이 들어간다. 6개 도구까지 검사하려면 `python -m icd_mcp.smoke --assets "$FY2022" --tokenizer "$QWEN3_8B/tokenizer.json"`을 사용한다.

## 탐색과 검토 도구 10개

```bash
python -m icd_mcp.server --assets "$FY2022" --candidates examples/mcp/codes.json
```

서버는 표준입출력으로 MCP 클라이언트의 요청을 기다린다. 문서별 코드 문자열 배열을 로컬 파일로 전달한다. 생략하면 빈 목록에서 탐색을 시작한다. 같은 문서와 세션에서 발급된 ID를 후속 조회에 쓴다.

| 기능 | 도구 | 인자 |
| --- | --- | --- |
| 색인과 특수표 | `index` | `kind`에 main, drug, neoplasm, external 중 하나와 `term` |
| 하위 용어 | `subterms` | 앞서 받은 `entry_id` |
| 공식 표제와 포함어 | `titles` | `field`에 title 또는 inclusion과 `term` |
| 계층 | `hierarchy` | `code`와 `direction`에 parents, children, siblings 중 하나 |
| 표제의 11개 구분 축 | `compare_codes` | `code`, `other`, `axis` |
| 분류표 지시 | `check_rules` | `code`와 선택 사항인 `field` |
| 선행·추가 코드 지시 | `check_dependencies` | `code`와 선택 사항인 `field` |
| 지시 원문 | `read_rule` | 앞서 받은 `reference` |
| 코딩 지침 검색 | `search_guideline` | `keywords` |
| 지침 절 원문 | `read_guideline` | 앞서 받은 `section` |

Python에서 같은 도구를 직접 호출할 수도 있다. 공개 자료는 재사용하고 `document()`는 문서마다 새로 만든다. 질문별로 `QueryMCP`를 분리한다.

```python
import os
from icd_mcp.backend import ReferenceLibrary
from icd_mcp.doc_mcp import QueryMCP

library = ReferenceLibrary(os.environ["FY2022"])
doc = library.document()
q = QueryMCP(doc, "Q1", ["M25.561", "M25.562"])
print(q.call("compare_codes", {"code":"M25.561", "other":"M25.562", "axis":"laterality"}))
hit = q.call("search_guideline", {"keywords":"13 laterality"})
assert hit["items"][0]["section"] == "I.B.13"
print(q.call("read_guideline", {"section":"I.B.13"})["pages"])
print(doc.ledger)
```

탐색 결과는 페이지당 5개씩 보여 준다. `next_page`가 있으면 같은 인자와 해당 페이지로 이어간다. `no_information`, `ambiguous_arguments`, `already_queried`, `search_failed`를 구분한다. `executed`와 `reused`는 실제 조회와 문서 캐시 사용을 구분한다. 공식 용어가 일치해도 해당 입원의 임상 근거는 원문에서 별도로 확인한다.

## 후보 고정 검증과 E2 근거 묶음

```bash
python -m icd_mcp.verify.verify_server --assets "$FY2022" \
  --document examples/mcp/questions.json --profile krel
python -m icd_mcp.verify.context_tool --assets "$FY2022" \
  --document examples/mcp/questions.json
```

- [질문 파일](../examples/mcp/questions.json)은 한 문서의 `doc`, 고유 `q`, `concept`, `search`, 원문 인용 배열 `quotes`, 후보 배열 `codes`를 담는다. 유효한 FY2022 코드와 원문 근거가 필요하다. 질문에 없는 코드와 다른 문서의 근거는 사용할 수 없다.
- `index`, `check`, `guideline`은 `query_id`와 `codes`를 받는다. `compare_codes`, `hierarchy`는 `query_id`, `code`, `peer`를 받는다. `read_rule`, `check_dependencies`는 `query_id`, `code`로 시작해 반환된 `reference`로 세부 문구를 읽는다. 다른 질문의 후보를 참조할 때는 지원하는 도구에 `peer_query`도 보낸다. 각 항목의 `next_page`를 확인한다.
- 기본 `e2`는 질문당 최대 10개라는 원래 입력 조건을 유지한다. 이식본에 추가한 `krel`은 전달된 후보를 모두 검사한다. 문서 Top-50의 순서와 질문별 출처 보존은 호출자가 담당한다. `rank`는 전달한 배열 안의 순서다. 질문당 50개를 새로 뽑지 않는다.
- `verification_context`는 E2용이다. `query_id`를 받아 분기, 차이점, 지침과 규칙을 반환한다. [수집 코드](verify/context_tool.py)의 `prepare`는 도구별 실행 집계도 반환한다. 선조회는 호스트 호출로 집계한다.

## 기존 문서 검토 에이전트

KREL Top-50 고정 후보 실험은 [v4 실행기](v4/README.md)를 사용한다.

[공통 지시](agent/instructions.md), [도구 선택](agent/route.md), [도구별 설명](agent/tools.json), [판정과 병합](agent/decision.py), [재검토](agent/shortlist.py), [실행기](agent/run.py)를 사용한다. 기존 8B 환경은 [GPU 의존성](../requirements-gpu.txt)을 참조한다. 모델 경로와 출력 폴더는 서버 내부 경로로 지정한다.

```bash
python -m icd_mcp.agent.run --assets "$FY2022" --model "$QWEN3_8B" \
  --document examples/mcp/agent.json --profile krel --arm D \
  --output .local-run/mcp-synthetic-run
```

- [에이전트 입력](../examples/mcp/agent.json)은 노트 전문과 질문별 질의, 원문 인용, 순서가 있는 후보 배열이다. 기본 `original`은 질문당 30개, `krel`은 가변 길이를 받는다. 코드 비교와 제출에는 점을 뺀 ID를 쓴다. 빈 입력은 호출 전에 따로 기록한다.
- 기존 에이전트의 `B`는 도구 없이 판정하고 `D`는 10개 도구를 선택할 수 있다. 질문별 판정, 후보 재검토, 문서 병합 순서로 수행한다. 재검토는 한 묶음에 10개씩 전체를 순회한다. `D`는 새 후보를 발견할 수 있고 도구 호출 없이 끝날 수도 있다.
- 이식한 실행기는 같은 Qwen3-8B Thinking 설정을 [기존 엔진](../e2/generation.py)으로 한 번에 한 요청씩 보낸다. 시드 42, 문맥 40,960, `max_tokens=None`을 쓴다. 기존 에이전트의 반복·파싱·스키마 오류에 대한 샘플링 재시도와 기술 실패 상태를 보존한다.
- `--profile krel`은 입력 크기 호환 옵션이다. 저장된 KREL 출력의 연결, 고정 후보 검증과 추가 탐색의 분리, 정답 대조는 실험 호스트에서 별도로 수행한다. 이 모듈은 KREL 검색이나 재순위화를 실행하지 않는다.

## 기존 참조 블록 실험

```bash
python -m icd_mcp.blocks.serve --assets "$FY2022" --tokenizer "$QWEN3_8B/tokenizer.json"
```

[클라이언트](blocks/client.py), [수집](blocks/collect.py), [프롬프트·스키마·교체 판정](blocks/prompt.py)을 제공한다. `check`, `read_rule`, `hierarchy`, `index`, `guideline`의 고정 블록을 구성하고 `titles`도 지원한다. 이 서버의 블록 표시 범위는 과거 실험 재현용이다.

공식 자료와 캐시, 모델과 토크나이저, 실제 임상 자료, 질문, 예측, 로그와 인증 정보는 저장소에 넣지 않는다. 예시 외 입력과 실행 결과는 격리된 서버의 비공개 경로에 보관한다.
