import { describe, expect, test } from 'bun:test'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { TeacherFocus, TeacherSubmissions, trendLabel } from '../components/education/TeacherOverview.tsx'

const render = (component, props) => renderToStaticMarkup(React.createElement(component, props))
const roster = [
  { student_id: 2, display_name: '甲同学' },
  { student_id: 3, display_name: '乙同学' },
  { student_id: 4, display_name: '丙同学' },
]
const learnerHref = (id) => '/education/teacher/courses/10/learners/' + id
const submissionHref = (id) => '/education/teacher/submissions/' + id

describe('教师提交列表', () => {
  test('多次提交分组展示，零分有效，复核中的已评分记录不重复计数', () => {
    const html = render(TeacherSubmissions, {
      binding: { recipients: roster }, submissionHref, learnerHref,
      rows: [
        { student_id: 2, submission_id: 'latest', pending_review: false, effective_grade: null },
        { student_id: 3, submission_id: 'review', pending_review: true, effective_grade: { score: 12, maximum_score: 20 } },
        { student_id: 2, submission_id: 'old', pending_review: false, effective_grade: { score: 0, maximum_score: 20 } },
      ],
    })
    for (const text of ['2 / 3 人已提交', '待批阅 1 份', '待复核 1 份', '已评分 1 份',
      '共提交 2 次', '0 / 20 分', '12 / 20 分', '丙同学', '去批阅', '处理复核', '查看评分']) {
      expect(html).toContain(text)
    }
    expect(html.match(/甲同学/g)).toHaveLength(1)
    for (const id of [2, 3, 4]) expect(html).toContain(learnerHref(id))
    for (const id of ['latest', 'review', 'old']) expect(html).toContain(submissionHref(id))
  })

  test('个人补练只统计这次布置的学生', () => {
    const html = render(TeacherSubmissions, {
      binding: { recipients: [roster[1]], personal_practice: true }, rows: [], submissionHref, learnerHref,
    })
    expect(html).toContain('个人补练')
    expect(html).toContain('0 / 1 人已提交')
    expect(html).toContain('乙同学')
    expect(html).not.toContain('甲同学')
  })
})

describe('本次教学重点', () => {
  const props = {
    state: { profile_dimensions: {
      short_term_state: { evidence_ids: ['current'], latest_assignment_title: '补练', latest_score: 0, latest_max_score: 5 },
      long_term_performance: { overall_trend: 'persistent_error' },
    } },
    issues: [
      { evidence_id: 'before', status: 'Bad', error_subtype: 'misread_prompt', error_subtype_label: '早期审题错误' },
      { evidence_id: 'current', status: 'Bad', error_subtype: 'boundary_omission', error_subtype_label: '边界遗漏' },
    ],
    progress: [], allowed: new Set(['current', 'before']), pointName: () => '条件分支', onEvidence: () => {},
  }
  test('优先解释本轮错误及处理方法，旧错因不再展示为当前问题', () => {
    const html = render(TeacherFocus, props)
    expect(html).toContain('0 / 5 分')
    expect(html).toContain('同类问题再次出现')
    expect(html).toContain('条件分支 · 边界遗漏')
    expect(html).toContain('等于、大于临界值')
    expect(html).not.toContain('早期审题错误')
  })
  test('缺少授权时不展示旧结论、分数或作答入口', () => {
    expect(render(TeacherFocus, { ...props, allowed: new Set(['before']) })).toBe('')
  })
  test('稳定及回落状态具有各自的说明', () => {
    expect(trendLabel('stable_good')).toBe('近期表现稳定')
    expect(trendLabel('regressing')).toBe('近期错误增加')
  })
})
