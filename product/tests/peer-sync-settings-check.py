"""Two unchanged official Mac Desktops; disposable Profiles, synthetic bill, loopback only."""
from contextlib import ExitStack
import os
import re
from pathlib import Path
import socket
from playwright.sync_api import expect, sync_playwright
import official_desktop_check as desktop
from fresh_profile_fixture import fresh_test_home


def start(stack, playwright, tag):
    home = Path(stack.enter_context(fresh_test_home('alcor-peer-settings-' + tag + '-')))
    with desktop.desktop(playwright, home, tag + '-baseline'):
        pass
    desktop.native_cli(home, tag + '-install', 'add', str(desktop.PACK), '--ignore-scripts')
    page, errors = stack.enter_context(desktop.desktop(playwright, home, tag + '-settings'))
    dialog = desktop.settings(page)
    dialog.get_by_role('button', name='设备同步', exact=True).click()
    screen = dialog.locator('[data-peer-sync]')
    expect(screen.get_by_text('同步已暂停', exact=True)).to_be_visible()
    expect(screen.get_by_role('switch', name='在这台设备上同步')).not_to_be_checked()
    expect(screen.locator('select,input,textarea,details,summary')).to_have_count(0)
    assert '127.0.0.1' not in screen.inner_text() and 'iroh' not in screen.inner_text()
    screen.get_by_role('button', name='连接设置').click()
    expect(screen.get_by_role('radio', name=re.compile('^同一网络'))).to_be_checked()
    screen.get_by_role('radio', name='跨网络连接', exact=False).check()
    expect(screen.get_by_role('button', name='开启同步')).to_be_disabled()
    screen.get_by_label('使用公共试验中继', exact=False).check()
    expect(screen.get_by_role('button', name='开启同步')).to_be_enabled()
    screen.get_by_role('radio', name=re.compile('^同一网络')).check()
    screen.get_by_role('button', name='网络参数').click()
    assert screen.get_by_label('本机监听地址').input_value() == control(page,'status')['suggestedHost']
    screen.get_by_label('本机监听地址').select_option('127.0.0.1')
    with socket.socket() as port:
        port.bind(('127.0.0.1', 0))
        local_port = port.getsockname()[1]
    screen.get_by_label('端口', exact=True).fill(str(local_port))
    screen.get_by_role('button', name='开启同步').click()
    expect(screen.get_by_text('同步已开启', exact=True)).to_be_visible()
    started = control(page, 'status')
    assert started['enabled'] and started['self'] == started['owner'] and len(started['self']) == 64
    assert started['host'] == '127.0.0.1' and started['port'] == local_port
    return page, screen, started['self'], errors


def control(page, op, **params):
    return desktop.rpc(page, 'alcorOrganizer/peerSync', {'request': {'op': op, **params}})


def bill(page, method, **args):
    return desktop.rpc(page, 'alcorOrganizer/business', {'request': {'domain': 'bills', 'method': method, 'arguments': args}})


desktop.PACK = Path(os.environ.get('STELLA_SECRETARY_REVIEW_PACK', str(desktop.PACK)))
desktop.ARTIFACTS.mkdir(parents=True, exist_ok=True)
desktop.verify_release()
with sync_playwright() as playwright, ExitStack() as stack:
    a, first, owner, errors_a = start(stack, playwright, 'peer-a')
    b, second, member, errors_b = start(stack, playwright, 'peer-b')
    for profile, keys in ((a, ('a1', 'a2')), (b, ('b1',))):
        for key in keys:
            bill(profile, 'create_ledger', id='seed-' + key, name='两端已有账单', currency='CNY',
                 amount_minor=20, entry_type='expense', occurred_at='2026-12-01T09:30:00+08:00')
    first.get_by_role('button', name='添加设备').click()
    expect(first.get_by_role('checkbox', name='账单', exact=True)).to_be_checked()
    first.get_by_role('button', name='生成配对邀请').click()
    expect(first.get_by_role('button', name='复制邀请')).to_be_visible()
    expect(first.locator('textarea[readonly]')).to_have_count(0)
    # Exercise the documented manual fallback without writing a code to the personal OS clipboard.
    a.evaluate('''Object.defineProperty(navigator,"clipboard",{value:{writeText(){return Promise.reject(new Error("permission denied"))}},configurable:true})''')
    first.get_by_role('button', name='复制邀请').click()
    invitation = first.get_by_label('此处不能使用剪贴板，请手动复制邀请')
    expect(invitation).not_to_have_value('')
    second.get_by_role('button', name='添加设备').click()
    second.get_by_role('button', name='用邀请加入').click()
    second.get_by_label('配对邀请', exact=True).fill(invitation.input_value())
    a.evaluate('''Object.defineProperty(navigator,"clipboard",{value:{async writeText(value){
      if(!value.startsWith("alcor1.")) throw new Error("not an invitation")
    }},configurable:true})''')
    first.get_by_role('button', name='复制邀请').click()
    expect(first.get_by_text('邀请已复制。')).to_be_visible()
    expect(first.locator('textarea[readonly]')).to_have_count(0)
    first.get_by_role('button', name='返回设备同步').click()
    second.get_by_role('button', name='核对邀请').click()
    expect(second.get_by_text(' '.join(owner[i:i+8] for i in range(0, 64, 8)), exact=True)).to_be_visible()
    second.get_by_label('本机名称').fill('书房电脑')
    join = second.locator('.alcor-peer-panel').filter(has=b.get_by_role('button', name='申请加入'))
    for label in ('事务', '日程', '同步本机的修改'):
        join.get_by_label(label, exact=True).uncheck()
    expect(second.get_by_role('button', name='申请加入')).to_be_disabled()
    second.get_by_role('button', name='预览合并').click()
    plan = second.get_by_role('table', name='首次合并预览')
    expect(plan.locator('tbody td')).to_have_text(['1', '2', '0', '0'])
    assert '两端已有账单' not in plan.inner_text()
    second.get_by_role('button', name='申请加入').click()
    a.bring_to_front()
    approval = first.get_by_role('button', name='指纹一致，批准')
    expect(approval).to_be_visible(timeout=15000)
    expect(first.get_by_text(' '.join(member[i:i+8] for i in range(0, 64, 8)), exact=True)).to_be_visible()
    expect(first.get_by_role('table', name='首次合并预览').locator('tbody td')).to_have_text(['2', '1', '0', '0'])
    request = first.locator('.alcor-peer-card').filter(has=a.get_by_role('heading', name='等待批准'))
    request.screenshot(path=str(desktop.ARTIFACTS / 'peer-approval.png'), animations='disabled',
                       style='.alcor-peer-fingerprint{font-size:0}.alcor-peer-fingerprint::after{content:"设备指纹已遮盖";font-size:12px}')
    approval.click()
    b.bring_to_front()
    expect(second.get_by_role('button', name='立即同步')).to_be_visible(timeout=50000)
    second.get_by_role('button', name='连接设置').click()
    expect(second.get_by_text('账单 · 只读', exact=True)).to_be_visible()
    second.get_by_role('button', name='处理冲突').click()
    second.get_by_role('button', name='查看冲突').click()
    expect(second.get_by_text('没有待处理的冲突。')).to_be_visible()
    second.get_by_role('button', name='返回设备同步').click()
    bill(a, 'create_ledger', id='peer-demo', name='合成账单', currency='CNY', amount_minor=1234,
         entry_type='expense', occurred_at='2026-12-02T09:30:00+08:00')
    second.get_by_role('button', name='立即同步').click()
    expect(second.get_by_text('同步请求已完成', exact=True)).to_be_visible(timeout=15000)
    received = bill(b, 'get_ledger', id='peer-demo')
    assert received['amount_minor'] == 1234 and received['name'] == '合成账单'
    peer = control(b, 'status')['peers'][0]
    assert peer['id'] == owner and peer['route'] == 'network' and peer['lastSync']
    first.get_by_role('button', name='立即同步').click()
    expect(first.get_by_text('同步请求已完成', exact=True)).to_be_visible(timeout=15000)
    expect(first.locator('details,summary')).to_have_count(0)
    expect(first.locator('textarea')).to_have_count(0)
    assert 'alcor1.' not in first.inner_text()
    expect(first.locator('.alcor-peer-feedback')).to_be_empty(timeout=8000)
    assert '127.0.0.1' not in first.inner_text() and '指纹' not in first.inner_text()
    expect(first.get_by_role('button', name='处理冲突')).to_have_count(0)
    # Only redact the physical host name in shared screenshots. All peer records are synthetic.
    redaction = '[data-local-name] { font-size:0 !important } [data-local-name]::after { content:"这台 Mac";font-size:16px }'
    first.screenshot(path=str(desktop.ARTIFACTS / 'peer-devices.png'), animations='disabled', style=redaction)
    a.emulate_media(color_scheme='dark')
    expect(a.locator('body')).to_have_attribute('data-ds-dark-theme', '')
    first.screenshot(path=str(desktop.ARTIFACTS / 'peer-devices-dark.png'), animations='disabled', style=redaction)
    a.emulate_media(color_scheme='light')
    expect(a.locator('body')).not_to_have_attribute('data-ds-dark-theme', '')
    original_size = a.evaluate('({width:innerWidth,height:innerHeight})')
    a.set_viewport_size({'width':640,'height':760})
    expect(first.get_by_role('button',name='添加设备')).to_be_visible()
    assert first.evaluate('node => node.scrollWidth <= node.clientWidth + 1')
    first.screenshot(path=str(desktop.ARTIFACTS / 'peer-devices-narrow.png'), animations='disabled', style=redaction)
    a.set_viewport_size(original_size)
    first.get_by_role('button', name='管理设备：书房电脑').click()
    first.get_by_role('button', name='管理授权').click()
    first.get_by_label('事务', exact=True).check()
    first.get_by_role('button', name='保存授权').click()
    expect(first.get_by_text('等待该成员同意授权调整', exact=False)).to_be_visible()
    second.get_by_role('button', name='立即同步').click()
    expect(second.get_by_role('button', name='拒绝调整')).to_be_visible(timeout=50000)
    assert control(b, 'status')['local']['domains'] == ['bills']
    second.get_by_role('button', name='拒绝调整').click()
    expect(second.get_by_text('已拒绝授权调整', exact=True)).to_be_visible()
    assert control(b, 'status')['local']['domains'] == ['bills']
    a.bring_to_front()
    expect(first.get_by_text('等待该成员同意授权调整', exact=False)).to_have_count(0,timeout=50000)
    first.get_by_role('button', name='保存授权').click()
    second.get_by_role('button', name='立即同步').click()
    second.get_by_role('button', name='同意调整').click(timeout=50000)
    expect(second.get_by_text('已同意授权调整', exact=True)).to_be_visible()
    b.bring_to_front()
    second.get_by_role('button', name='连接设置').click()
    expect(second.get_by_text('账单、事务 · 只读', exact=True)).to_be_visible(timeout=50000)
    second.get_by_role('button', name='返回设备同步').click()
    assert set(control(b, 'status')['local']['domains']) == {'bills','tasks'}
    for page, screen in ((b, second), (a, first)):
        screen.get_by_role('switch', name='在这台设备上同步').click()
        expect(screen.get_by_text('同步已暂停', exact=True)).to_be_visible()
        assert not control(page, 'status')['enabled']
    # The normal home switch resumes the last safe network without a protocol or port form.
    first.get_by_role('switch', name='在这台设备上同步').click()
    expect(first.get_by_text('同步已开启', exact=True)).to_be_visible()
    assert control(a,'status')['host'] == '127.0.0.1'
    first.get_by_role('switch', name='在这台设备上同步').click()
    expect(first.get_by_text('同步已暂停', exact=True)).to_be_visible()
    restarted = control(a, 'start', mode='iroh', host='127.0.0.1', port=control(a,'status')['port'], relay='https://127.0.0.1:1')
    assert restarted['enabled'] and restarted['mode'] == 'iroh' and restarted['self'] == owner
    assert not control(a, 'pause')['enabled']
    assert not errors_a and not errors_b, (errors_a, errors_b)
    print('PASS: two official shared Hosts, loopback TLS, human device approvals, read-only bill replica, pause.')
