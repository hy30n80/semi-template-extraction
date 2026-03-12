#!/usr/bin/env python3
"""
BIRD Evidence 통합 데이터의 템플릿 검증 및 수정 도구

문제: question의 semi_template_m2에는 [m2_1]만 있는데, 
     sql의 semi_template_m2에는 [m2_0]과 [m2_1]이 모두 존재하는 경우
     evidence의 semi_template_m2에는 [m2_0]만 있는데,
     question/sql에는 [m2_0]이 없는 경우
해결: sql에만 있는 [m2_0]을 원래 값으로 복원
     evidence에만 있는 [m2_0]을 원래 값으로 복원
"""

import json
import os
import re
import argparse
from typing import Dict, List, Set, Tuple

def extract_template_tokens(template: str) -> Set[str]:
    """템플릿에서 [m2_x] 형태의 토큰들을 추출합니다."""
    pattern = r'\[m2_\d+\]'
    return set(re.findall(pattern, template))

def count_masking_tokens(template: str) -> int:
    """템플릿에서 [m2_x] 형태의 고유한 토큰 개수를 카운트합니다."""
    pattern = r'\[m2_\d+\]'
    tokens = re.findall(pattern, template)
    return len(set(tokens))  # 중복 제거하여 고유한 토큰 개수만 카운트

def find_missing_tokens(question_tokens: Set[str], sql_tokens: Set[str]) -> Set[str]:
    """SQL에만 있고 question에 없는 토큰들을 찾습니다."""
    return sql_tokens - question_tokens

def restore_missing_tokens(sql_template: str, literals: List[Dict], missing_tokens: Set[str]) -> str:
    """누락된 토큰들을 원래 값으로 복원합니다."""
    result = sql_template
    
    # m2 리터럴에서 해당 토큰 찾기
    for i, lit in enumerate(literals):
        token = f"[m2_{i}]"
        if token in missing_tokens:
            original_value = str(lit['value'])
            original_type = lit.get('original_type', 'str')
            
            # 데이터 타입에 따라 따옴표 처리
            if original_type in ['int', 'float']:
                # 숫자 리터럴: 따옴표 없이 치환
                result = result.replace(token, original_value)
            else:
                # 문자열 리터럴: 따옴표와 함께 치환
                result = result.replace(f"'{token}'", f"'{original_value}'")
                result = result.replace(f'"{token}"', f'"{original_value}"')
    
    return result

def process_json_file(file_path: str) -> Tuple[int, int, List[Dict], Dict[int, int]]:
    """JSON 파일을 처리하여 템플릿을 검증하고 수정합니다."""
    print(f"처리 중: {file_path}")
    
    with open(file_path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    
    fixed_count = 0
    total_count = len(data)
    masking_count_stats = {}  # 마스킹 개수별 템플릿 수
    
    for item in data:
        if 'question' not in item or 'sql' not in item or 'literals' not in item:
            continue
            
        question_template = item['question'].get('semi_template_m2', '')
        sql_template = item['sql'].get('semi_template_m2', '')
        literals = item['literals'].get('m2', [])
        
        if not question_template or not sql_template or not literals:
            continue
        
        # 템플릿에서 토큰 추출
        question_tokens = extract_template_tokens(question_template)
        sql_tokens = extract_template_tokens(sql_template)
        
        # 누락된 토큰 찾기
        missing_tokens = find_missing_tokens(question_tokens, sql_tokens)
        
        if missing_tokens:
            print(f"  ID {item.get('id', 'unknown')}: SQL 누락된 토큰 {missing_tokens}")
            
            # SQL 템플릿 수정
            fixed_sql_template = restore_missing_tokens(sql_template, literals, missing_tokens)
            item['sql']['semi_template_m2'] = fixed_sql_template
            
            fixed_count += 1
        
        # Evidence 처리 (선택사항)
        if 'evidence' in item:
            evidence_template = item['evidence'].get('semi_template_m2', '')
            if evidence_template:
                evidence_tokens = extract_template_tokens(evidence_template)
                
                # Evidence에만 있고 NLQ/SQL에 없는 토큰들 찾기 (#여기가 문제였네 ㅋㅋ)
                all_question_sql_tokens = question_tokens
                evidence_missing_tokens = evidence_tokens - all_question_sql_tokens
                
                if evidence_missing_tokens:
                    print(f"  ID {item.get('id', 'unknown')}: Evidence 누락된 토큰 {evidence_missing_tokens}")
                    
                    # Evidence 템플릿 수정
                    fixed_evidence_template = restore_missing_tokens(evidence_template, literals, evidence_missing_tokens)
                    item['evidence']['semi_template_m2'] = fixed_evidence_template
                    
                    fixed_count += 1
        
        # 최종 question 템플릿의 마스킹 개수 카운트
        final_question_template = item['question'].get('semi_template_m2', '')
        masking_count = count_masking_tokens(final_question_template)
        masking_count_stats[masking_count] = masking_count_stats.get(masking_count, 0) + 1
    
    return fixed_count, total_count, data, masking_count_stats

def main():
    parser = argparse.ArgumentParser(description="BIRD Evidence 템플릿 검증 및 수정 도구")
    parser.add_argument("--input-dir", type=str, 
                       default="semi-template-extraction/data/preprocessed",
                       help="입력 디렉토리 경로 (기본값: semi-template-extraction/data/preprocessed)")
    parser.add_argument("--output-dir", type=str, 
                       default="semi-template-extraction/data/validated",
                       help="출력 디렉토리 경로 (기본값: semi-template-extraction/data/validated)")
    parser.add_argument("--dry-run", action="store_true",
                       help="실제 수정 없이 검증만 수행")
    
    args = parser.parse_args()
    
    input_dir = args.input_dir
    output_dir = args.output_dir
    
    if not os.path.exists(input_dir):
        print(f"입력 디렉토리가 존재하지 않습니다: {input_dir}")
        return
    
    # 출력 디렉토리 생성
    if not args.dry_run:
        os.makedirs(output_dir, exist_ok=True)
    
    # JSON 파일들 찾기
    json_files = []
    for file in os.listdir(input_dir):
        if file.endswith('.json'):
            json_files.append(os.path.join(input_dir, file))
    
    if not json_files:
        print(f"JSON 파일을 찾을 수 없습니다: {input_dir}")
        return
    
    print(f"발견된 JSON 파일: {len(json_files)}개")
    print("=" * 60)
    
    total_fixed = 0
    total_processed = 0
    db_masking_stats = {}  # 데이터베이스별 마스킹 개수 통계
    
    for json_file in json_files:
        if "_bird_" not in os.path.basename(json_file):
            continue
        try:
            fixed_count, file_total, data, masking_stats = process_json_file(json_file)
            total_fixed += fixed_count
            total_processed += file_total
            
            # 데이터베이스 이름 추출 (파일명에서)
            db_name = os.path.basename(json_file).replace('preprocessed_', '').replace('.json', '')
            db_masking_stats[db_name] = masking_stats
            
            if not args.dry_run:
                # 파일 저장 (수정이 없어도 validated 결과를 남김)
                base_name = os.path.basename(json_file)
                if base_name.startswith("preprocessed_"):
                    out_name = base_name.replace("preprocessed_", "validated_", 1)
                else:
                    out_name = f"validated_{base_name}"
                output_file = os.path.join(output_dir, out_name)
                with open(output_file, 'w', encoding='utf-8') as f:
                    json.dump(data, f, indent=4, ensure_ascii=False)
                print(f"  -> 결과 파일 저장: {output_file}")
            
        except Exception as e:
            print(f"파일 처리 중 오류 발생: {json_file} - {e}")
    
    print("=" * 60)
    print(f"처리 완료!")
    print(f"총 처리된 항목: {total_processed}개")
    print(f"수정된 항목: {total_fixed}개")
    
    if args.dry_run:
        print("(dry-run 모드: 실제 파일은 수정되지 않았습니다)")
    
    # 마스킹 개수별 템플릿 수 출력
    print("\n" + "=" * 60)
    print("📊 각 데이터베이스별 마스킹 개수별 템플릿 수")
    print("=" * 60)
    
    for db_name, masking_stats in sorted(db_masking_stats.items()):
        print(f"\n🗃️ {db_name}:")
        total_templates = sum(masking_stats.values())
        print(f"   총 템플릿 수: {total_templates}개")
        
        # 마스킹 개수별로 정렬하여 출력
        for masking_count in sorted(masking_stats.keys()):
            template_count = masking_stats[masking_count]
            percentage = (template_count / total_templates) * 100 if total_templates > 0 else 0
            print(f"   {masking_count}개 마스킹: {template_count}개 템플릿 ({percentage:.1f}%)")
    
    # 전체 통계
    print(f"\n📈 전체 통계:")
    all_masking_counts = {}
    for db_stats in db_masking_stats.values():
        for masking_count, template_count in db_stats.items():
            all_masking_counts[masking_count] = all_masking_counts.get(masking_count, 0) + template_count
    
    total_all_templates = sum(all_masking_counts.values())
    for masking_count in sorted(all_masking_counts.keys()):
        template_count = all_masking_counts[masking_count]
        percentage = (template_count / total_all_templates) * 100 if total_all_templates > 0 else 0
        print(f"   {masking_count}개 마스킹: {template_count}개 템플릿 ({percentage:.1f}%)")

if __name__ == "__main__":
    main()
