import argparse
import json
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlglot import TokenType, Tokenizer, expressions as exp, parse_one


EHRSQL_DB_NAMES = {"eicu", "mimic_iii"}
SCIENCE_DB_PREFIXES = ("cordis", "oncomx", "sdss")
SCIENCE_DB_EXPLICIT_NAMES = {
    "cordis_temporary",
    "oncomx_v1_0_25_small",
    "skyserver_dr16_2020_11_30",
}
BIRD_DB_NAMES = {
    "california_schools",
    "card_games",
    "codebase_community",
    "debit_card_specializing",
    "european_football_2",
    "financial",
    "formula_1",
    "student_club",
    "superhero",
    "thrombosis_prediction",
    "toxicology",
}
BENCHMARK_DIALECT = {
    "ehrsql": "sqlite",
    "sciencebenchmark": "postgres",
    "bird": "sqlite",
}


def detect_benchmark(db_name: str) -> str:
    """Infer benchmark type from db_name using hard-coded rules."""
    lowered = (db_name or "").lower()

    if lowered in EHRSQL_DB_NAMES:
        return "ehrsql"

    if lowered in BIRD_DB_NAMES:
        return "bird"

    if lowered in SCIENCE_DB_EXPLICIT_NAMES:
        return "sciencebenchmark"

    if any(lowered == prefix or lowered.startswith(f"{prefix}_") for prefix in SCIENCE_DB_PREFIXES):
        return "sciencebenchmark"

    raise ValueError(
        f"Unknown db_name '{db_name}'. "
        f"Supported EHRSQL={sorted(EHRSQL_DB_NAMES)}, "
        f"Science names={sorted(SCIENCE_DB_EXPLICIT_NAMES)}, "
        f"Science prefixes={SCIENCE_DB_PREFIXES}, "
        f"BIRD={sorted(BIRD_DB_NAMES)}"
    )


def _normalize(value: str, case_sensitive: bool) -> str:
    return value if case_sensitive else value.lower()


def _schema_table_names(schema: Optional[Dict[str, Any]]) -> List[str]:
    if not schema:
        return []
    table_names = schema.get("table_names_original") or schema.get("table_names") or []
    return [str(x) for x in table_names]


def _schema_column_names(schema: Optional[Dict[str, Any]]) -> List[Tuple[int, str]]:
    if not schema:
        return []

    column_names = schema.get("column_names_original") or schema.get("column_names") or []

    result: List[Tuple[int, str]] = []
    for col in column_names:
        if isinstance(col, (list, tuple)) and len(col) == 2:
            try:
                table_id = int(col[0])
            except Exception:
                continue
            result.append((table_id, str(col[1])))
    return result


def _find_column_context(column_node: exp.Column) -> Tuple[Optional[exp.Select], List[Tuple[str, Optional[str]]]]:
    """Find the nearest SELECT context and table candidates from its FROM clause."""
    current = column_node.parent
    select_node = None

    while current:
        if isinstance(current, exp.Select):
            select_node = current
            break
        current = current.parent

    if not select_node:
        return None, []

    tables: List[Tuple[str, Optional[str]]] = []
    from_node = select_node.find(exp.From)
    if from_node:
        for table in from_node.find_all(exp.Table):
            table_name = str(table.this)
            alias = str(table.alias) if getattr(table, "alias", None) else None
            tables.append((table_name, alias))

    return select_node, tables


def _find_table_by_schema(
    column_name: str,
    available_tables: List[str],
    schema: Optional[Dict[str, Any]],
) -> Optional[str]:
    table_names = _schema_table_names(schema)
    column_names = _schema_column_names(schema)

    if not table_names or not column_names:
        return None

    lowered_column_name = column_name.lower()

    for candidate_table in available_tables:
        for table_id, col in column_names:
            if table_id < 0 or table_id >= len(table_names):
                continue
            if col.lower() != lowered_column_name:
                continue
            schema_table = table_names[table_id]
            if schema_table.lower() == candidate_table.lower():
                return schema_table

    return None


def resolve_column_to_table_column(
    column_node: exp.Column,
    tree: exp.Expression,
    benchmark: str,
    schema: Optional[Dict[str, Any]],
) -> str:
    """Resolve alias.column or bare column into table.column where possible."""
    if benchmark == "ehrsql" or not schema:
        return column_node.sql()

    table_names = _schema_table_names(schema)
    column_names = _schema_column_names(schema)

    if not table_names or not column_names:
        return column_node.sql()

    col_name = str(column_node.this) if hasattr(column_node, "this") else column_node.sql()

    alias_to_table: Dict[str, str] = {}
    default_table: Optional[str] = None
    for node in tree.find_all(exp.Table):
        table_name = str(node.this)
        if getattr(node, "alias", None):
            alias_to_table[str(node.alias)] = table_name
        elif default_table is None:
            default_table = table_name

    if getattr(column_node, "table", None):
        alias = str(column_node.table)
        actual_table = alias_to_table.get(alias)
        if actual_table:
            return f"{actual_table}.{col_name}"
        return f"{alias}.{col_name}"

    _, context_tables = _find_column_context(column_node)
    if context_tables:
        available_tables = [table_name for table_name, _ in context_tables]
        matched_table = _find_table_by_schema(col_name, available_tables, schema)
        if matched_table:
            return f"{matched_table}.{col_name}"
        if available_tables:
            return f"{available_tables[0]}.{col_name}"

    if default_table:
        return f"{default_table}.{col_name}"

    lowered_col_name = col_name.lower()
    for table_id, col in column_names:
        if table_id < 0 or table_id >= len(table_names):
            continue
        if col.lower() == lowered_col_name:
            return f"{table_names[table_id]}.{col_name}"

    return column_node.sql()


def _get_literal_type(literal_node: exp.Literal, original_sql: str) -> str:
    """Infer literal type from AST value + original SQL quoting context."""
    value_str = str(literal_node.this)

    if f"'{value_str}'" in original_sql or f'"{value_str}"' in original_sql:
        return "str"

    lowered = value_str.lower()
    if lowered in {"true", "false"}:
        return "bool"

    try:
        if "." in value_str:
            float(value_str)
            return "float"
        int(value_str)
        return "int"
    except ValueError:
        return "str"


def _collect_target_literals(sql: str, dialect: str, case_sensitive: bool) -> Set[str]:
    target_literals: Set[str] = set()
    tok_stream = Tokenizer(dialect=dialect).tokenize(sql)

    for tok in tok_stream:
        if tok.token_type in {TokenType.STRING, TokenType.NUMBER, TokenType.BOOLEAN}:
            literal_value = tok.text.strip("'\"")
            target_literals.add(_normalize(literal_value, case_sensitive))

    return target_literals


def extract_evidence_literals(evidence_text: str, case_sensitive: bool) -> Set[str]:
    """
    Extract literal-like values from evidence text.
    - numbers (int/float)
    - quoted strings ('...' or "...")
    """
    number_pattern = r"\b\d+(?:\.\d+)?\b"
    string_pattern = r"'([^']*)'|\"([^\"]*)\""

    numbers = re.findall(number_pattern, evidence_text or "")
    strings = re.findall(string_pattern, evidence_text or "")

    result: Set[str] = set()

    for num in numbers:
        result.add(_normalize(num, case_sensitive))

    for match in strings:
        value = match[0] if match[0] else match[1]
        value = value.strip()
        if value:
            result.add(_normalize(value, case_sensitive))

    return result


def extract_literals_with_columns(
    tree: exp.Expression,
    target_literals: Set[str],
    benchmark: str,
    schema: Optional[Dict[str, Any]],
    original_sql: str,
    case_sensitive: bool,
) -> List[Dict[str, Any]]:
    """Extract literals used in comparison / IN expressions with their linked column."""
    extracted_data: List[Dict[str, Any]] = []
    seen_values: Set[str] = set()

    def maybe_add(column_node: exp.Column, literal_node: exp.Literal) -> None:
        literal_raw = str(literal_node.this)
        literal_norm = _normalize(literal_raw, case_sensitive)
        if literal_norm not in target_literals:
            return
        if literal_norm in seen_values:
            return

        resolved_column = resolve_column_to_table_column(column_node, tree, benchmark, schema)
        extracted_data.append(
            {
                "column_name": resolved_column,
                "value": literal_node.this,
                "original_type": _get_literal_type(literal_node, original_sql),
            }
        )
        seen_values.add(literal_norm)

    for comp in tree.find_all((exp.EQ, exp.GT, exp.LT, exp.GTE, exp.LTE, exp.NEQ)):
        column_node, literal_node = None, None
        if isinstance(comp.left, exp.Column) and isinstance(comp.right, exp.Literal):
            column_node, literal_node = comp.left, comp.right
        elif isinstance(comp.right, exp.Column) and isinstance(comp.left, exp.Literal):
            column_node, literal_node = comp.right, comp.left

        if column_node and literal_node:
            maybe_add(column_node, literal_node)

    for in_expr in tree.find_all(exp.In):
        if isinstance(in_expr.this, exp.Column):
            column_node = in_expr.this
            for literal_node in in_expr.expressions:
                if isinstance(literal_node, exp.Literal):
                    maybe_add(column_node, literal_node)

    return extracted_data


def to_literal_kv(literals: List[Dict[str, Any]]) -> Dict[str, str]:
    """
    Convert internal literal list into key-value format.
    Example:
      [{"value": "A"}, {"value": "B"}] -> {"0": "A", "1": "B"}
    """
    return {str(i): str(lit.get("value", "")) for i, lit in enumerate(literals)}


def create_indexed_template(text: str, literals: List[Dict[str, Any]], method_prefix: str, case_sensitive: bool) -> str:
    """Mask literal values in NLQ text using [mX_i] tokens."""
    template = text

    indexed_literals = sorted(
        enumerate(literals),
        key=lambda item: len(str(item[1]["value"])),
        reverse=True,
    )

    for i, item in indexed_literals:
        original_value = str(item["value"])
        mask = f"[{method_prefix}_{i}]"
        pattern = r"\b" + re.escape(original_value) + r"\b"
        flags = 0 if case_sensitive else re.IGNORECASE
        template = re.sub(pattern, mask, template, flags=flags)

    return template


def create_indexed_sql_template(
    tree: exp.Expression,
    literals: List[Dict[str, Any]],
    method_prefix: str,
    dialect: str,
    case_sensitive: bool,
) -> str:
    """Mask literal values in SQL while preserving quote style for strings."""
    result_sql = tree.sql(dialect=dialect)

    sorted_literals = sorted(
        enumerate(literals),
        key=lambda item: len(str(item[1]["value"])),
        reverse=True,
    )

    for i, literal_info in sorted_literals:
        original_value = str(literal_info["value"])
        original_type = literal_info.get("original_type", "str")
        mask = f"[{method_prefix}_{i}]"

        if original_type in {"int", "float", "bool"}:
            pattern = r"\b" + re.escape(original_value) + r"\b"
            flags = 0 if case_sensitive else re.IGNORECASE
            result_sql = re.sub(pattern, mask, result_sql, flags=flags)
            continue

        if case_sensitive:
            result_sql = result_sql.replace(f"'{original_value}'", f"'{mask}'")
            result_sql = result_sql.replace(f'"{original_value}"', f'"{mask}"')
        else:
            single_quoted = re.escape(f"'{original_value}'")
            double_quoted = re.escape(f'"{original_value}"')
            result_sql = re.sub(single_quoted, f"'{mask}'", result_sql, flags=re.IGNORECASE)
            result_sql = re.sub(double_quoted, f'"{mask}"', result_sql, flags=re.IGNORECASE)

    return result_sql


def extract_template_tokens(template: str) -> Set[str]:
    return set(re.findall(r"\[m2_\d+\]", template))


def restore_missing_tokens(sql_template: str, literals: List[Dict[str, Any]], missing_tokens: Set[str]) -> str:
    """Restore [m2_i] tokens to original values when NLQ does not contain those masks."""
    result = sql_template

    for i, lit in enumerate(literals):
        token = f"[m2_{i}]"
        if token not in missing_tokens:
            continue

        original_value = str(lit["value"])
        original_type = lit.get("original_type", "str")

        if original_type in {"int", "float", "bool"}:
            result = result.replace(token, original_value)
        else:
            result = result.replace(f"'{token}'", f"'{original_value}'")
            result = result.replace(f'"{token}"', f'"{original_value}"')

    return result


def validate_sql_template(
    question_template: str,
    sql_template: str,
    literals: List[Dict[str, Any]],
    evidence_template: Optional[str] = None,
) -> str:
    """
    Keep SQL masks only when they are grounded in NLQ (and optional evidence).
    - non-BIRD: NLQ only
    - BIRD(with evidence): NLQ + evidence
    """
    question_tokens = extract_template_tokens(question_template)
    allowed_tokens = set(question_tokens)
    if evidence_template:
        allowed_tokens |= extract_template_tokens(evidence_template)

    sql_tokens = extract_template_tokens(sql_template)
    missing_tokens = sql_tokens - allowed_tokens

    if not missing_tokens:
        return sql_template

    return restore_missing_tokens(sql_template, literals, missing_tokens)


def process_single(
    nlq: str,
    sql: str,
    db_name: str,
    schema: Optional[Dict[str, Any]],
    evidence: Optional[str] = None,
    case_sensitive: bool = False,
) -> Dict[str, Any]:
    """
    Unified preprocess + validation for one example.

    Input:
      - nlq
      - sql
      - db_name
      - schema (get_table_schema output; can be None for EHR-style fallback)
      - evidence (optional, used for BIRD preprocess/validation)

    Output:
      - sql_semi_template
      - literals
    """
    benchmark = detect_benchmark(db_name)
    dialect = BENCHMARK_DIALECT[benchmark]

    tree = parse_one(sql, dialect=dialect)

    target_literals = _collect_target_literals(sql, dialect, case_sensitive)
    if benchmark == "bird" and evidence:
        target_literals.update(extract_evidence_literals(evidence, case_sensitive))

    literals = extract_literals_with_columns(
        tree=tree,
        target_literals=target_literals,
        benchmark=benchmark,
        schema=schema,
        original_sql=sql,
        case_sensitive=case_sensitive,
    )

    question_template = create_indexed_template(nlq, literals, "m2", case_sensitive)
    evidence_template = (
        create_indexed_template(evidence, literals, "m2", case_sensitive)
        if benchmark == "bird" and evidence
        else None
    )
    sql_template = create_indexed_sql_template(tree, literals, "m2", dialect, case_sensitive)
    fixed_sql_template = validate_sql_template(
        question_template,
        sql_template,
        literals,
        evidence_template=evidence_template,
    )

    return {
        "sql_semi_template": fixed_sql_template,
        "literals": to_literal_kv(literals),
    }


def _pick_first(record: Dict[str, Any], keys: List[str]) -> Any:
    for key in keys:
        if key in record:
            return record[key]
    return None


def process_records(records: List[Dict[str, Any]], case_sensitive: bool = False) -> List[Dict[str, Any]]:
    """Batch helper for JSON array inputs."""
    results: List[Dict[str, Any]] = []
    for idx, record in enumerate(records):
        nlq = _pick_first(record, ["NLQ", "nlq", "question"])
        sql = _pick_first(record, ["SQL", "sql", "query"])
        db_name = _pick_first(record, ["db_name", "db", "db_id"])
        schema = _pick_first(record, ["schema", "db_schema", "dbSchema"])
        evidence = _pick_first(record, ["evidence", "Evidence"])

        if not isinstance(nlq, str) or not isinstance(sql, str) or not isinstance(db_name, str):
            raise ValueError(
                f"record[{idx}] missing required fields: NLQ/question, SQL/query, db_name/db/db_id"
            )

        result = process_single(
            nlq=nlq,
            sql=sql,
            db_name=db_name,
            schema=schema if isinstance(schema, dict) else None,
            evidence=evidence if isinstance(evidence, str) else None,
            case_sensitive=case_sensitive,
        )
        results.append(result)

    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Unified SQL semi-template processor")
    parser.add_argument("--input-json", required=True, help="Input JSON path (dict or list)")
    parser.add_argument("--output-json", required=True, help="Output JSON path")
    parser.add_argument(
        "--case-sensitive",
        action="store_true",
        help="Enable case-sensitive literal matching (default: False)",
    )
    args = parser.parse_args()

    with open(args.input_json, "r", encoding="utf-8") as f:
        payload = json.load(f)

    if isinstance(payload, dict):
        records = [payload]
        single = True
    elif isinstance(payload, list):
        records = payload
        single = False
    else:
        raise ValueError("input json must be an object or an array")

    results = process_records(records, case_sensitive=args.case_sensitive)
    output_payload: Any = results[0] if single else results

    with open(args.output_json, "w", encoding="utf-8") as f:
        json.dump(output_payload, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
