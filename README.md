# Semi-Template Extraction Guide

명화형,
이 폴더는 내가 워크로드 만들 때 썼던 파이프라인 중에서 **앞 2단계**만 따로 빼둔 거야.
대상 벤치마크는 **EHRSQL, ScienceBenchmark, BIRD**야.

## 폴더 구조

- `data/raw`: 입력(raw) 데이터 넣는 곳
- `data/preprocessed`: 1차 전처리 결과가 생성되는 곳
- `data/validated`: 2차 검증/보정 결과가 생성되는 곳

지금은 이해하기 쉽도록 예시 파일도 이 3개 폴더 안에 넣어둔 상태야.
실제로 돌릴 때는 `data/raw` 안의 데이터를 명화형 데이터셋으로 바꿔서 실행하면 돼.

## 입력(raw) 구조

`semi-template-extraction/data/raw`를 아래 형태로 맞춰주면 바로 실행 가능해.

```text
data/raw/
  EHRSQL/
    eicu/{train,valid}.json
    mimic_iii/{train,valid}.json
  ScienceBenchmark/
    cordis/{seed,synth,dev}.json
    oncomx/{seed,synth,dev}.json
    sdss/{seed,synth,dev}.json
  BIRD/
    dev.json
```

## Legacy Pipeline (Before March 19)

아래 내용은 기존 preprocess/validated 2단계 파이프라인 기준이다.

## 단계별로 뭐가 생성되는지

### 1) preprocess 단계 (`data/preprocessed` 생성)

여기서는 raw 데이터에서 질문/SQL을 파싱해서 literal 마스킹 템플릿을 만든다.

- 출력 파일명: `preprocessed_<benchmark>_<split>_<db>.json`
- 예: `preprocessed_ehrsql_dev_eicu.json`

스크립트별 역할:

- `src/datasets/preprocess_ehrsql.py`
  - EHRSQL 전처리
  - `m1`(value 기반), `m2`(SQL 토큰 기반) 둘 다 생성
- `src/datasets/preprocess_sciencebenchmark.py`
  - ScienceBenchmark 전처리
  - 실제로는 `m2` 중심 (`m1`은 비어 있는 구조)
- `src/datasets/preprocess_bird.py`
  - BIRD 전처리
  - question/sql/evidence까지 같이 처리

### 2) validated 단계 (`data/validated` 생성)

여기서는 preprocess 결과를 검증하면서,
질문과 SQL(그리고 BIRD는 evidence) 사이에 마스킹 불일치가 있으면 복원/보정해준다.

- 출력 파일명: `validated_<benchmark>_<split>_<db>.json`
- 예: `validated_ehrsql_dev_eicu.json`

스크립트별 역할:

- `src/datasets/validate_and_fix_templates.py`
  - EHRSQL/ScienceBenchmark용
  - question과 sql의 마스크 불일치 보정
  - `_bird_` 파일은 자동 스킵
- `src/datasets/validate_and_fix_templates_bird.py`
  - BIRD용
  - question/sql + evidence까지 불일치 보정
  - `_bird_` 파일만 처리

## Quickstart

```bash
# 1) raw 데이터 준비
#    semi-template-extraction/data/raw 아래에 데이터 배치

# 2) 실행
bash semi-template-extraction/run_pipeline.sh
```

## 수동 실행

```bash
# preprocess
python semi-template-extraction/src/datasets/preprocess_ehrsql.py
python semi-template-extraction/src/datasets/preprocess_sciencebenchmark.py
python semi-template-extraction/src/datasets/preprocess_bird.py

# validated
python semi-template-extraction/src/datasets/validate_and_fix_templates.py
python semi-template-extraction/src/datasets/validate_and_fix_templates_bird.py
```

## March 19, Update

아래는 새로 추가된 통합 처리 방식(`unified_template_processor.py`)이다.
기존 파이프라인과 별도로, 단일 입력 포맷으로 바로 처리할 수 있다.

벤치마크별 스크립트를 거치지 않고 아래 단일 스크립트로
`<NLQ, SQL, db_name, schema, evidence(optional)>` 입력을 바로 처리할 수 있다.
입력 방식은 JSON 파일 모드(`--input-json`)를 사용한다.

- 스크립트: `src/datasets/unified_template_processor.py`
- 출력: `sql_semi_template`, `literals`
- 내부 동작:
  - `db_name` 기준으로 benchmark 추론(EHRSQL / ScienceBenchmark / BIRD)
  - preprocess + validation을 한 번에 수행
  - BIRD인 경우 `evidence`를 함께 받아 리터럴 추출/검증에 반영

### Benchmark Routing Rule (`db_name` 기준)

`unified_template_processor.py`는 `db_name` 문자열만 보고 벤치마크를 분기한다.
분기 우선순위는 아래와 같다.

1. `EHRSQL_DB_NAMES`와 정확히 일치하면 `ehrsql`
2. `BIRD_DB_NAMES`와 정확히 일치하면 `bird`
3. `SCIENCE_DB_PREFIXES` 접두어로 시작하면 `sciencebenchmark`
4. 위 규칙에 모두 해당하지 않으면 에러(`Unknown db_name`)

현재 상수 값:

- `EHRSQL_DB_NAMES`: `{"eicu", "mimic_iii"}`
- `BIRD_DB_NAMES`: `{"california_schools", "card_games", "codebase_community", "debit_card_specializing", "european_football_2", "financial", "formula_1", "student_club", "superhero", "thrombosis_prediction", "toxicology"}`
- `SCIENCE_DB_PREFIXES`: `("cordis", "oncomx", "sdss", "skyserver")`

Dialect 매핑:

- `ehrsql` -> `sqlite`
- `sciencebenchmark` -> `postgres`
- `bird` -> `sqlite`

입력 방식:

1. JSON 파일 모드: `--input-json` (JSON object 또는 array)
2. 출력 경로: `--output-json`

예시 (JSON 파일 모드):

```bash
python semi-template-extraction/src/datasets/unified_template_processor.py \
  --input-json /path/to/input.json \
  --output-json /path/to/output.json
```

입력 JSON 예시(단일 레코드, literal 2개):

```json
{
  "nlq": "Find rows where bond type is '-' and atom element is 'o'.",
  "sql": "SELECT bond.bond_type FROM bond JOIN atom ON bond.atom_id = atom.atom_id WHERE bond.bond_type = '-' AND atom.element = 'o'",
  "evidence": "Bond type '-' and element 'o' are key conditions.",
  "db_name": "toxicology",
  "db_schema": null
}
```

출력 JSON 예시(단일 레코드):

```json
{
  "sql_semi_template": "SELECT bond.bond_type FROM bond JOIN atom ON bond.atom_id = atom.atom_id WHERE bond.bond_type = '[m2_0]' AND atom.element = '[m2_1]'",
  "literals": {
    "0": "-",
    "1": "o"
  }
}
```
