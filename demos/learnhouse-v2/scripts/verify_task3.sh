#!/usr/bin/env bash
# 从任意目录运行任务三离线验收，不使用现有课程数据库。
set -euo pipefail
cd "$(dirname "$0")/../../.."
if [[ $# -gt 1 || (${1:-} != "" && ${1:-} != --no-browser) ]]; then
  echo "用法：bash verify_task3.sh [--no-browser]" >&2
  exit 2
fi
if [[ $EUID -eq 0 ]]; then
  echo "临时 PostgreSQL 的 initdb 需要普通用户。" >&2
  exit 2
fi
demo=demos/learnhouse-v2
log=$(mktemp)
trap 'rm -f "$log"' EXIT
total=0
run_suite() {
  local title=$1 count
  shift
  echo "正在验证 $title"
  if ! python "$@" >"$log" 2>&1; then
    cat "$log" >&2
    exit 1
  fi
  # unittest 在跳过整组测试时也可能返回成功。
  count=$(sed -nE 's/^Ran ([0-9]+) tests? in .*/\1/p' "$log")
  if [[ ! $count =~ ^[1-9][0-9]*$ ]] || ! grep -qx 'OK' "$log"; then
    cat "$log" >&2
    echo "未完整执行 $title，请检查依赖和跳过原因。" >&2
    exit 1
  fi
  total=$((total + count))
  echo "$title 通过 $count 项"
}
run_suite 练习策略与编排 -m unittest discover -s tests -p 'test_practice*.py'
run_suite 题库匹配 -m unittest discover -s tests -p test_question_matching.py
run_suite V2交接 -m unittest discover -s tests -p test_profile_handoff.py
cd "$demo"
run_suite 三人两轮与个人补练 -m unittest discover -s integration/tests -p test_three_student_rounds.py
run_suite 补练成效 -m unittest discover -s integration/tests -p 'test_practice_outcome*.py'
run_suite 推荐集成 -m unittest discover -s integration/tests -p 'test_recommendation*.py'
run_suite 画像联调 -m unittest discover -s integration/tests -p test_online_profile_recommendation.py
run_suite 生成联调 -m unittest discover -s integration/tests -p 'test_generation*.py'
run_suite 资源契约 -m unittest discover -s integration/tests -p test_resource_view_contract.py
if [[ ${1:-} != --no-browser ]]; then
  run_suite 浏览器闭环 integration/tests/browser_recommendation.py
else
  echo "按选项排除浏览器验收。"
fi
echo "合计通过 $total 项"
