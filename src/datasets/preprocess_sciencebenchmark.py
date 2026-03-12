import json
import os
import argparse
from sqlglot import Tokenizer, TokenType, parse_one, expressions as exp

# 전역 변수 (main 함수에서 설정됨)
SRC_BASE_PATH = "semi-template-extraction/data/raw/ScienceBenchmark"
DST_BASE_PATH = "semi-template-extraction/data/preprocessed"
DBS = ["cordis", "oncomx", "sdss"]
SPS = ["seed", "synth", "dev"]
CASE_SENSITIVE = False  # 기본값: 대소문자 구분하지 않음


def get_table_schema(db_name: str):
    """
    데이터베이스의 테이블 스키마 정보를 로드합니다.
    """
    # db_name이 "cordis_temporary" 같은 경우 "cordis"로 변환
    base_db_name = db_name.split('_')[0] if '_' in db_name else db_name
    
    schema_path = f"data/source/ScienceBenchmark/{base_db_name}/tables.json"
    try:
        with open(schema_path, 'r', encoding='utf-8') as f:
            schema = json.load(f)
        return schema[0]  # 첫 번째 요소가 스키마 정보
    except:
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
    column_names = schema.get("column_names", [])
    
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
    
    # 테이블 정보가 없는 경우, 기본 테이블이나 스키마에서 찾기
    if default_table:
        # FROM 절에 기본 테이블이 있는 경우 사용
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
    # PostgreSQL 방언을 명시적으로 지정하여 원본 문법 유지
    original_sql = tree.sql(dialect="postgres")
    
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


def preprocess(src_path: str, sp: str, count: list[int]) -> list[dict]:
    preprocessed_data = []
    with open(src_path, "r", encoding='utf-8') as f:
        exs = json.load(f)
        for ex in exs:
            sql_query = ex["query"]
            
            # SQL을 한 번만 파싱하여 재사용
            try:
                tree = parse_one(sql_query, dialect="postgres")
            except Exception:
                print(f"Failed to parse SQL at index {count[0] if sp != 'dev' else count[1]} in {src_path}: {sql_query}")
                continue

            # --- M1 방식 처리 (ScienceBenchmark는 value 필드가 없으므로 빈 값) ---
            literals_m1 = []  # ScienceBenchmark는 M1 방식의 리터럴 정보가 없음
            semi_template_m1 = ""  # M1 방식은 빈 값
            
            # --- M2 방식 처리 ---
            tok_stream_m2 = Tokenizer(dialect="postgres").tokenize(sql_query)
            target_literals_m2 = set()
            for tok in tok_stream_m2:
                if tok.token_type in {TokenType.STRING, TokenType.NUMBER, TokenType.BOOLEAN}:
                    literal_value = tok.text.strip("'\"")
                    if CASE_SENSITIVE:
                        target_literals_m2.add(literal_value)
                    else:
                        # 대소문자 구분하지 않는 경우 소문자로 통일
                        target_literals_m2.add(literal_value.lower())
            
            literals_m2 = extract_literals_with_columns(tree, target_literals_m2, ex["db_id"], sql_query)
            semi_template_m2 = create_indexed_sql_template(tree, literals_m2, "m2")

            # --- 결과 통합 ---
            if sp == "dev":
                eid = count[1]
            else:
                eid = count[0]
                
            d = {
                'id': eid,
                "source": f"ScienceBenchmark-{sp}",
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
                "literals": {
                    "m1": literals_m1,
                    "m2": literals_m2
                }
            }
            preprocessed_data.append(d)
            
            if sp == "dev":
                count[1] += 1
            else:
                count[0] += 1
                
    return preprocessed_data


def main():
    """메인 함수"""
    # 전역 변수 선언
    global SRC_BASE_PATH, DST_BASE_PATH, CASE_SENSITIVE
    
    parser = argparse.ArgumentParser(description="ScienceBenchmark 데이터 전처리")
    parser.add_argument("--case-sensitive", action="store_true", 
                       help="대소문자를 구분하여 처리 (기본값: False)")
    parser.add_argument("--src-path", type=str, default=SRC_BASE_PATH,
                       help=f"소스 데이터 경로 (기본값: {SRC_BASE_PATH})")
    parser.add_argument("--dst-path", type=str, default=DST_BASE_PATH,
                       help=f"출력 데이터 경로 (기본값: {DST_BASE_PATH})")
    
    args = parser.parse_args()
    
    # 전역 변수 설정
    SRC_BASE_PATH = args.src_path
    DST_BASE_PATH = args.dst_path
    CASE_SENSITIVE = args.case_sensitive
    
    # 저장 경로가 없으면 생성
    os.makedirs(DST_BASE_PATH, exist_ok=True)
    
    print(f"대소문자 구분: {'예' if CASE_SENSITIVE else '아니오'}")
    print(f"소스 경로: {SRC_BASE_PATH}")
    print(f"출력 경로: {DST_BASE_PATH}")
    print("=" * 60)
    
    # --- 메인 실행 로직 ---
    for db in DBS:
        count = [0, 0]  # 0: train, 1: dev
        for sp in SPS:
            src_path = os.path.join(SRC_BASE_PATH, db, sp + ".json")
            preprocessed_data = preprocess(src_path, sp, count)

            split_name = "dev" if sp == "dev" else "train"
            dst_name = f"preprocessed_sciencebenchmark_{split_name}_{db}.json"
            dst_path = os.path.join(DST_BASE_PATH, dst_name)
                
            with open(dst_path, "w", encoding='utf-8') as f:
                json.dump(preprocessed_data, f, indent=4, ensure_ascii=False)

        print(f"Processed train: {count[0]} & dev: {count[1]} examples from {db}")

    print("\nIntegration processing with indexed masks complete.")
    print(f"Results are saved in: {DST_BASE_PATH}")


if __name__ == "__main__":
    main()
