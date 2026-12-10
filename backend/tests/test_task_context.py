from backend.task_context import (
    layout_resolution_request,
    new_task_context,
    record_clarification,
    record_confirmation,
    record_pending_question,
    record_proposal,
    record_revision,
    render_task_context,
)


def test_task_context_keeps_original_goal_answers_plan_revisions_and_confirmation():
    context = new_task_context('把整页改成太阳能板介绍', '<html></html>', 4)
    context = record_pending_question(context, {
        'question': '要改写整篇还是一个模块？',
        'options': [{'label': '整篇', 'recommended': True}, {'label': '一个模块'}],
    })
    context = record_clarification(context, context['pending_clarification'], '整篇')
    proposal = {
        'task_type': 'describe', 'requirements': '重写太阳能板介绍',
        'execution_plan': '重写整页介绍并保留未相关模块。',
    }
    context = record_proposal(context, proposal)
    context = record_revision(context, '加上适用屋顶的场景', proposal)
    revised = {**proposal, 'requirements': '重写介绍并补充屋顶应用场景'}
    context = record_confirmation(context, revised)

    serialized = render_task_context(context)
    assert context['original_request'] == '把整页改成太阳能板介绍'
    assert context['clarifications'][0]['answer'] == '整篇'
    assert context['revisions'][0]['request'] == '加上适用屋顶的场景'
    assert context['confirmed_operation'] == revised
    assert '把整页改成太阳能板介绍' in serialized
    assert '整篇' in serialized
    assert '加上适用屋顶的场景' in serialized


def test_layout_resolution_request_does_not_drop_nonempty_layout_guidance():
    combined = layout_resolution_request(
        '原始目标：调整第一个完整模块',
        '视觉方向：增强层次感',
        '澄清回答：包含标题',
        '视觉方向：增强层次感',
    )

    assert '调整第一个完整模块' in combined
    assert '增强层次感' in combined
    assert '包含标题' in combined
    assert combined.count('增强层次感') == 1
