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

## 스크립트별 default 값

### `src/datasets/preprocess_ehrsql.py`
- `--src-path`: `semi-template-extraction/data/raw/EHRSQL`
- `--dst-path`: `semi-template-extraction/data/preprocessed`
- `--case-sensitive`: `False`

### `src/datasets/preprocess_sciencebenchmark.py`
- `--src-path`: `semi-template-extraction/data/raw/ScienceBenchmark`
- `--dst-path`: `semi-template-extraction/data/preprocessed`
- `--case-sensitive`: `False`

### `src/datasets/preprocess_bird.py`
- `--src-path`: `semi-template-extraction/data/raw/BIRD/dev.json`
- `--dst-path`: `semi-template-extraction/data/preprocessed`
- `--split`: `dev` (`dev` 또는 `train`)
- `--case-sensitive`: `False`

### `src/datasets/validate_and_fix_templates.py`
- `--input-dir`: `semi-template-extraction/data/preprocessed`
- `--output-dir`: `semi-template-extraction/data/validated`
- `--dry-run`: `False`

### `src/datasets/validate_and_fix_templates_bird.py`
- `--input-dir`: `semi-template-extraction/data/preprocessed`
- `--output-dir`: `semi-template-extraction/data/validated`
- `--dry-run`: `False`

## 추가로 전달할 포인트

- 현재 추출 자체는 `m1`, `m2` 둘 다 생성되는 구조가 있어.
- 내가 실제 워크로드 만들 때는 **`m2` 기반 semi-template**을 사용했어.
- 그래서 이 구조도 raw -> preprocessed -> validated로 한 번 보면,
  최종적으로 `data/validated`에 내가 워크로드에서 쓴 semi-template 결과가 모인다고 보면 돼.
