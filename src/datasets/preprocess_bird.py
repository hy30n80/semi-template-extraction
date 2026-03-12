import json
import os
import argparse
from sqlglot import Tokenizer, TokenType, parse_one, expressions as exp

# 전역 변수 (main 함수에서 설정됨)
SRC_BASE_PATH = "semi-template-extraction/data/raw/BIRD/dev.json"
DST_BASE_PATH = "semi-template-extraction/data/preprocessed"
CASE_SENSITIVE = False  # 기본값: 대소문자 구분하지 않음


def get_table_schema(db_name: str):
    """
    데이터베이스의 테이블 스키마 정보를 로드합니다.
    """
    schema_path = f"data/source/BIRD/dev_tables.json"
    try:
        with open(schema_path, 'r', encoding='utf-8') as f:
            schemas = json.load(f)
            # 해당 db_id에 맞는 스키마 찾기
            for schema in schemas:
                if schema.get("db_id") == db_name:
                    return schema
        return None
    except:
        return None


def find_column_context(column_node):
    """컬럼이 속한 SELECT 문의 FROM 절을 찾습니다"""
    current = column_node.parent
    select_node = None
    
    # SELECT 노드 찾기
    while current:
        if isinstance(current, exp.Select):
            select_node = current
            break
        current = current.parent
    
    if not select_node:
        return None, []
    
    # FROM 절에서 테이블들 찾기
    tables = []
    from_node = select_node.find(exp.From)
    if from_node:
        for table in from_node.find_all(exp.Table):
            table_name = str(table.this)
            alias = str(table.alias) if hasattr(table, 'alias') and table.alias else None
            tables.append((table_name, alias))
    
    return select_node, tables


def find_table_by_schema(column_name, available_tables, schema):
    """스키마에서 컬럼이 실제로 존재하는 테이블을 찾습니다"""
    if not schema:
        return None
    
    table_names = schema.get("table_names_original", [])
    column_names = schema.get("column_names_original", [])
    
    # 각 테이블에서 컬럼 존재 여부 확인
    for table_name in available_tables:
        for table_id, col in column_names:
            if col == column_name and table_id < len(table_names) and table_names[table_id] == table_name:
                return table_name
    
    return None


def resolve_column_to_table_column(column_node: exp.Column, db_name: str, tree: exp.Expression) -> str:
    """
    컬럼 노드를 table.column 형태로 변환합니다.
    alias.column -> table.column 또는 column -> table.column
    """
    schema = get_table_schema(db_name)
    if not schema:
        return column_node.sql()
    
    table_names = schema.get("table_names_original", [])
    column_names = schema.get("column_names_original", [])
    
    # 컬럼명 추출
    col_name = str(column_node.this) if hasattr(column_node, 'this') else column_node.sql()
    
    # FROM 절에서 별칭과 테이블명 매핑 찾기
    alias_to_table = {}
    default_table = None  # 별칭이 없는 기본 테이블
    
    for node in tree.find_all(exp.Table):
        if hasattr(node, 'alias') and node.alias:
            alias = str(node.alias)
            table_name = str(node.this)
            alias_to_table[alias] = table_name
        else:
            # 별칭이 없는 테이블이 있다면 기본 테이블로 설정
            if default_table is None:
                default_table = str(node.this)
    
    # 테이블 별칭이 있는 경우 (예: T1.start_year)
    if hasattr(column_node, 'table') and column_node.table:
        alias = str(column_node.table)
        if alias in alias_to_table:
            # 별칭을 실제 테이블명으로 변환
            actual_table = alias_to_table[alias]
            return f"{actual_table}.{col_name}"
        else:
            # 별칭을 찾지 못한 경우 별칭 그대로 사용
            return f"{alias}.{col_name}"
    
    # 테이블 정보가 없는 경우, 컨텍스트 기반으로 개선
    select_node, context_tables = find_column_context(column_node)
    if context_tables:
        # 컨텍스트에서 사용 가능한 테이블들 추출
        available_tables = [table_name for table_name, _ in context_tables]
        
        # 스키마에서 컬럼이 실제로 존재하는 테이블 찾기
        correct_table = find_table_by_schema(col_name, available_tables, schema)
        if correct_table:
            return f"{correct_table}.{col_name}"
        
        # 스키마에서 찾지 못한 경우, 컨텍스트의 첫 번째 테이블 사용
        if available_tables:
            return f"{available_tables[0]}.{col_name}"
    
    # 컨텍스트를 찾지 못한 경우, 기존 로직 사용
    if default_table:
        return f"{default_table}.{col_name}"
    
    # 스키마에서 찾기
    for table_id, col in column_names:
        if col == col_name and table_id < len(table_names):
            table_name = table_names[table_id]
            return f"{table_name}.{col_name}"
    
    # 찾지 못한 경우 원본 반환
    return column_node.sql()


def extract_literals_with_columns(tree: exp.Expression, target_literals: set, db_name: str, original_sql: str) -> list[dict]:
    """
    SQL AST(트리)를 탐색하여 특정 리터럴(target_literals)과 연관된 컬럼을 찾아 리스트로 반환합니다.
    예: WHERE T1.col = 'value' -> {"column_name": "table.column", "value": "value", "original_type": "str"}
    같은 값의 리터럴은 하나로 합쳐서 동일한 마스킹을 사용합니다.
    """
    extracted_data = []
    seen_values = set()  # 중복 방지를 위한 set
    
    def get_literal_type(literal_node, original_sql):
        """리터럴 노드의 실제 데이터 타입을 판단합니다.
        원본 SQL에서 따옴표로 감싸져 있는지 확인합니다."""
        value = literal_node.this
        value_str = str(value)
        
        # 원본 SQL에서 해당 값이 어떻게 나타나는지 확인
        # 따옴표로 감싸져 있으면 문자열, 아니면 숫자
        if f"'{value_str}'" in original_sql:
            return 'str'
        elif f'"{value_str}"' in original_sql:
            return 'str'
        else:
            # 따옴표가 없으면 숫자로 판단
            try:
                if '.' in value_str:
                    float(value_str)
                    return 'float'
                else:
                    int(value_str)
                    return 'int'
            except ValueError:
                # 숫자로 변환할 수 없으면 문자열
                return 'str'
    
    # 1. WHERE col = 'value', col > 10 등 비교 구문 처리
    for comp in tree.find_all((exp.EQ, exp.GT, exp.LT, exp.GTE, exp.LTE, exp.NEQ)):
        column_node, literal_node = None, None
        
        # 컬럼과 리터럴 노드 식별
        if isinstance(comp.left, exp.Column) and isinstance(comp.right, exp.Literal):
            column_node, literal_node = comp.left, comp.right
        elif isinstance(comp.right, exp.Column) and isinstance(comp.left, exp.Literal):
            column_node, literal_node = comp.right, comp.left
            
        if column_node:
            literal_value = str(literal_node.this)
            # 대소문자 처리에 따른 매칭
            if CASE_SENSITIVE:
                if literal_value in target_literals and literal_value not in seen_values:
                    resolved_column = resolve_column_to_table_column(column_node, db_name, tree)
                    extracted_data.append({
                        "column_name": resolved_column,
                        "value": literal_node.this,
                        "original_type": get_literal_type(literal_node, original_sql)
                    })
                    seen_values.add(literal_value)
            else:
                if literal_value.lower() in target_literals and literal_value not in seen_values:
                    resolved_column = resolve_column_to_table_column(column_node, db_name, tree)
                    extracted_data.append({
                        "column_name": resolved_column,
                        "value": literal_node.this,
                        "original_type": get_literal_type(literal_node, original_sql)
                    })
                    seen_values.add(literal_value)

    # 2. WHERE col IN ('v1', 'v2') 구문 처리
    for in_expr in tree.find_all(exp.In):
        if isinstance(in_expr.this, exp.Column):
            column_node = in_expr.this
            for literal_node in in_expr.expressions:
                if isinstance(literal_node, exp.Literal):
                    literal_value = str(literal_node.this)
                    # 대소문자 처리에 따른 매칭
                    if CASE_SENSITIVE:
                        if literal_value in target_literals and literal_value not in seen_values:
                            resolved_column = resolve_column_to_table_column(column_node, db_name, tree)
                            extracted_data.append({
                                "column_name": resolved_column,
                                "value": literal_node.this,
                                "original_type": get_literal_type(literal_node, original_sql)
                            })
                            seen_values.add(literal_value)
                    else:
                        if literal_value.lower() in target_literals and literal_value not in seen_values:
                            resolved_column = resolve_column_to_table_column(column_node, db_name, tree)
                            extracted_data.append({
                                "column_name": resolved_column,
                                "value": literal_node.this,
                                "original_type": get_literal_type(literal_node, original_sql)
                            })
                            seen_values.add(literal_value)
                    
    return extracted_data


def extract_evidence_literals(evidence_text: str) -> set:
    """Evidence 텍스트에서 리터럴 값들을 추출합니다."""
    import re
    
    # 숫자 패턴 (정수, 실수)
    number_pattern = r'\b\d+(?:\.\d+)?\b'
    numbers = re.findall(number_pattern, evidence_text)
    
    # 따옴표로 둘러싸인 문자열 패턴
    string_pattern = r"'([^']*)'|\"([^\"]*)\""
    strings = re.findall(string_pattern, evidence_text)
    
    # 문자열에서 실제 값만 추출
    string_values = []
    for match in strings:
        if match[0]:  # 작은따옴표
            string_values.append(match[0])
        elif match[1]:  # 큰따옴표
            string_values.append(match[1])
    
    # 모든 리터럴 값들을 set으로 반환
    all_literals = set()
    for num in numbers:
        all_literals.add(num)
    for string_val in string_values:
        if string_val.strip():  # 빈 문자열 제외
            all_literals.add(string_val)
    
    return all_literals


def create_indexed_template(text: str, literals: list[dict], method_prefix: str) -> str:
    """
    리터럴 목록을 인덱스 기반 마스킹으로 변환합니다.
    예: [m1_0], [m2_0] 형태로 변환
    단어 경계를 고려하여 정확한 단어만 마스킹합니다.
    """
    template = text
    import re
    
    # 긴 리터럴부터 치환해야 부분 문자열 문제를 방지
    indexed_literals = sorted(
        enumerate(literals), 
        key=lambda item: len(str(item[1]['value'])), 
        reverse=True
    )
    
    for i, item in indexed_literals:
        mask = f"[{method_prefix}_{i}]"
        original_value = str(item['value'])
        
        if CASE_SENSITIVE:
            # 대소문자 구분하여 단어 경계 고려한 치환
            # \b는 단어 경계를 의미 (알파벳/숫자와 비알파벳/비숫자 사이)
            pattern = r'\b' + re.escape(original_value) + r'\b'
            template = re.sub(pattern, mask, template)
        else:
            # 대소문자 구분하지 않고 단어 경계 고려한 치환
            pattern = r'\b' + re.escape(original_value) + r'\b'
            template = re.sub(pattern, mask, template, flags=re.IGNORECASE)
    
    return template


def create_indexed_sql_template(tree: exp.Expression, literals: list[dict], method_prefix: str) -> str:
    """
    SQL AST를 인덱스 기반 마스킹으로 변환합니다.
    원본 SQL의 데이터 타입을 유지하면서 마스킹합니다.
    테이블 별칭은 마스킹하지 않고 리터럴 값만 마스킹합니다.
    """
    # SQLite 방언을 명시적으로 지정하여 원본 문법 유지
    original_sql = tree.sql(dialect="sqlite")
    
    # 리터럴 값과 인덱스 매핑 생성
    value_to_index = {}
    for i, literal_info in enumerate(literals):
        original_value = str(literal_info['value'])
        if CASE_SENSITIVE:
            value_to_index[original_value] = i
        else:
            # 대소문자 구분하지 않는 경우 소문자로 통일하여 매핑
            value_to_index[original_value.lower()] = i
    
    # 원본 SQL에서 리터럴을 찾아서 데이터 타입에 따라 마스킹
    result_sql = original_sql
    
    # 긴 리터럴부터 치환해야 부분 문자열 문제를 방지
    sorted_literals = sorted(
        enumerate(literals), 
        key=lambda item: len(str(item[1]['value'])), 
        reverse=True
    )
    
    for i, literal_info in sorted_literals:
        original_value = str(literal_info['value'])
        original_type = literal_info['original_type']
        mask = f"[{method_prefix}_{i}]"
        
        if CASE_SENSITIVE:
            # 정확한 매칭으로 치환 (단어 경계 고려)
            if original_value in value_to_index:
                import re
                # 숫자인지 문자열인지 판단하여 따옴표 처리
                if original_type in ['int', 'float']:
                    # 숫자 리터럴: 단어 경계를 고려하여 치환 (테이블 별칭과 구분)
                    pattern = r'\b' + re.escape(original_value) + r'\b'
                    result_sql = re.sub(pattern, mask, result_sql)
                else:
                    # 문자열 리터럴: 따옴표와 함께 치환
                    result_sql = result_sql.replace(f"'{original_value}'", f"'{mask}'")
                    result_sql = result_sql.replace(f'"{original_value}"', f'"{mask}"')
        else:
            # 대소문자 구분하지 않는 경우
            import re
            if original_value.lower() in value_to_index:
                if original_type in ['int', 'float']:
                    # 숫자 리터럴: 단어 경계를 고려하여 치환 (테이블 별칭과 구분)
                    pattern = r'\b' + re.escape(original_value) + r'\b'
                    result_sql = re.sub(pattern, mask, result_sql, flags=re.IGNORECASE)
                else:
                    # 문자열 리터럴: 따옴표와 함께 치환
                    pattern = re.escape(f"'{original_value}'")
                    result_sql = re.sub(pattern, f"'{mask}'", result_sql, flags=re.IGNORECASE)
                    pattern = re.escape(f'"{original_value}"')
                    result_sql = re.sub(pattern, f'"{mask}"', result_sql, flags=re.IGNORECASE)
    
    return result_sql


def preprocess(src_path: str, count: list[int]) -> list[dict]:
    preprocessed_data = []
    with open(src_path, "r", encoding='utf-8') as f:
        exs = json.load(f)
        for ex in exs:
            sql_query = ex["SQL"]  # BIRD에서는 "SQL" 필드 사용
            
            # SQL을 한 번만 파싱하여 재사용
            try:
                tree = parse_one(sql_query, dialect="sqlite")
            except Exception:
                print(f"Failed to parse SQL at index {count[0]} in {src_path}: {sql_query}")
                continue

            # --- M1 방식 처리 (BIRD는 value 필드가 없으므로 빈 값) ---
            literals_m1 = []  # BIRD는 M1 방식의 리터럴 정보가 없음
            semi_template_m1 = ""  # M1 방식은 빈 값
            
            # --- M2 방식 처리 ---
            tok_stream_m2 = Tokenizer(dialect="sqlite").tokenize(sql_query)
            target_literals_m2 = set()
            for tok in tok_stream_m2:
                if tok.token_type in {TokenType.STRING, TokenType.NUMBER, TokenType.BOOLEAN}:
                    literal_value = tok.text.strip("'\"")
                    if CASE_SENSITIVE:
                        target_literals_m2.add(literal_value)
                    else:
                        # 대소문자 구분하지 않는 경우 소문자로 통일
                        target_literals_m2.add(literal_value.lower())
            
            # Evidence에서도 리터럴 추출
            evidence_original = ex.get("evidence", "")
            if evidence_original:
                evidence_literals = extract_evidence_literals(evidence_original)
                target_literals_m2.update(evidence_literals)
            
            literals_m2 = extract_literals_with_columns(tree, target_literals_m2, ex["db_id"], sql_query)
            semi_template_m2 = create_indexed_sql_template(tree, literals_m2, "m2")

            # --- Evidence 마스킹 처리 ---
            evidence_semi_template_m1 = ""  # M1 방식은 빈 값
            evidence_semi_template_m2 = create_indexed_template(evidence_original, literals_m2, "m2") if evidence_original else ""

            # --- 결과 통합 ---
            d = {
                'id': count[0],
                "source": "BIRD-dev",
                "db": ex["db_id"],
                "question": {
                    "original": ex["question"],
                    "semi_template_m1": "",  # M1 방식은 빈 값
                    "semi_template_m2": create_indexed_template(ex["question"], literals_m2, "m2")
                },
                "sql": {
                    "original": sql_query,
                    "semi_template_m1": semi_template_m1,
                    "semi_template_m2": semi_template_m2
                },
                "evidence": {
                    "original": evidence_original,
                    "semi_template_m1": evidence_semi_template_m1,
                    "semi_template_m2": evidence_semi_template_m2
                },
                "literals": {
                    "m1": literals_m1,
                    "m2": literals_m2
                }
            }
            preprocessed_data.append(d)
            count[0] += 1
                
    return preprocessed_data


def main():
    """메인 함수"""
    # 전역 변수 선언
    global SRC_BASE_PATH, DST_BASE_PATH, CASE_SENSITIVE
    
    # BIRD 데이터베이스 목록
    # BIRD_DATABASES = [
    #     "california_schools", "card_games", "codebase_community", "debit_card_specializing",
    #     "european_football_2", "financial", "formula_1", "student_club", 
    #     "superhero", "thrombosis_prediction", "toxicology"
    # ]
    
    # 기본 선택 데이터베이스
    DEV_DATABASES = ["student_club", "formula_1", "codebase_community", "debit_card_specializing"]
    TRAIN_DATABASES = ["college_completion", "computer_student", "cs_semester", "university", 
    "european_football_1", "hockey", "ice_hockey_draft", "olympics", "professional_basketball", "soccer_2016",
    "codebase_comments", "social_media", "software_company", "talkingdata", "student_loan"]

    parser = argparse.ArgumentParser(description="BIRD 데이터 전처리")
    parser.add_argument("--case-sensitive", action="store_true", 
                       help="대소문자를 구분하여 처리 (기본값: False)")
    parser.add_argument("--src-path", type=str, default=SRC_BASE_PATH,
                       help=f"소스 데이터 경로 (기본값: {SRC_BASE_PATH})")
    parser.add_argument("--dst-path", type=str, default=DST_BASE_PATH,
                       help=f"출력 데이터 경로 (기본값: {DST_BASE_PATH})")
    parser.add_argument("--split", type=str, default="dev", choices=["dev", "train"],
                       help=f"처리할 데이터 분할 (기본값: dev)")
    
    args = parser.parse_args()
    
    # 데이터베이스 유효성 검사
    selected_split = args.split
    if selected_split not in ["dev", "train"]:
        print(f"오류: 지원하지 않는 데이터 분할: {selected_split}")
        print(f"지원되는 데이터 분할: dev, train")
        return
    
    if selected_split == "dev":
        selected_databases = DEV_DATABASES
    else:
        selected_databases = TRAIN_DATABASES
    
    # 전역 변수 설정
    SRC_BASE_PATH = args.src_path
    DST_BASE_PATH = args.dst_path
    CASE_SENSITIVE = args.case_sensitive
    
    # 저장 경로가 없으면 생성
    os.makedirs(DST_BASE_PATH, exist_ok=True)
    
    print(f"대소문자 구분: {'예' if CASE_SENSITIVE else '아니오'}")
    print(f"소스 경로: {SRC_BASE_PATH}")
    print(f"출력 경로: {DST_BASE_PATH}")
    print(f"선택된 데이터베이스: {selected_databases}")
    print("=" * 60)
    
    # --- 메인 실행 로직 ---
    count = [0]  # BIRD는 dev 데이터만 처리
    # src_path = os.path.join(SRC_BASE_PATH, "dev.json")
    src_path = SRC_BASE_PATH
    preprocessed_data = preprocess(src_path, count)
    
    # 선택된 데이터베이스만 필터링
    filtered_data = [item for item in preprocessed_data if item["db"] in selected_databases]
    
    # 데이터베이스별로 분리하여 저장
    db_data = {}
    for item in filtered_data:
        db_id = item["db"]
        if db_id not in db_data:
            db_data[db_id] = []
        db_data[db_id].append(item)
    
    # 각 데이터베이스별로 파일 저장
    for db_id, data in db_data.items():
        dst_name = f"preprocessed_bird_{selected_split}_{db_id}.json"
        dst_path = os.path.join(DST_BASE_PATH, dst_name)
        with open(dst_path, "w", encoding='utf-8') as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
        print(f"Saved {len(data)} examples for database: {db_id}")

    print(f"\nProcessed {count[0]} examples from BIRD {selected_split} data (전체)")
    print(f"Filtered to {len(filtered_data)} examples for selected {selected_split} databases")
    print(f"Split into {len(db_data)} {selected_split} database files")
    print("\nIntegration processing with indexed masks complete.")
    print(f"Results are saved in: {DST_BASE_PATH}/{selected_split}")


if __name__ == "__main__":
    main()
