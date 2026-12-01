"""Check Alcor sidebar disclosures and workspace scrolling in a disposable official Desktop."""
import json
import os
import re
import threading
from http.server import ThreadingHTTPServer
from uuid import uuid4
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

import official_desktop_check as desktop
from fresh_profile_fixture import fresh_test_home, initialize_fresh
from web_check import Provider, open_secretary


def seed_workspace_history(page, home):
    # New workspaces appear first; the oldest workspace contains the target conversation.
    target_id = None
    for index in range(18):
        path = home / f'测试工作区-{index:02}'
        path.mkdir()
        workspace = desktop.rpc(page, 'workspace/create', {'request': {'path': str(path)}})['workspace']
        if index == 0:
            created = desktop.rpc(page, 'session/create', {
                'request': {'workspaceId': workspace['workspaceId'], 'agentPreset': 'alcor'},
            })
            target_id = created['sessionId']
            desktop.rpc(page, 'session/prompt', {'request': {
                'sessionId': target_id, 'requestId': str(uuid4()), 'mode': 'queue', 'clientTimeZone': 'Asia/Shanghai',
                'content': [{'type': 'text', 'text': '独立侧栏验收'}],
            }})
            desktop.rpc(page, 'session/rename', {'request': {'sessionId': target_id, 'title': '归档整理会话-00'}})
    return target_id


def scroll_to(page, header, row, delta=2400):
    # Wheel inside the list, never focus/scroll the target locator programmatically.
    box = header.bounding_box()
    page.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] + 28)
    page.mouse.wheel(0, delta)
    expect(row).to_be_in_viewport(timeout=5000)


def check_collapsed_controls(page, rail, heading):
    leading = page.locator('[data-shell-leading]')
    opener, new_chat = leading.locator('[data-sidebar-opener]'), leading.get_by_role('button').nth(1)
    expect(page.locator('[data-sidebar-collapsed][data-animating]')).to_have_count(0)
    expect(heading).to_be_in_viewport()
    toolbar, content = leading.bounding_box(), heading.bounding_box()
    assert toolbar['x'] >= rail.bounding_box()['width'], (toolbar, rail.bounding_box())
    gap = content['y'] - (toolbar['y'] + toolbar['height'])
    assert 0 <= gap <= 22, (toolbar, content, gap)
    for control in (opener, new_chat):
        expect(control).to_be_in_viewport()
        control.click(trial=True)
    return opener, new_chat


def check_sidebar(page, home):
    page.set_viewport_size({'width': 1130, 'height': 690})
    rail = page.get_by_role('navigation', name='Alcor 应用导航')
    expect(rail).to_be_visible()
    expect(page.get_by_role('button', name=re.compile('切换使用模式'))).to_have_count(0)
    rail.get_by_role('button', name='日志', exact=True).click()
    expect(rail.get_by_role('button', name='日志', exact=True)).to_have_attribute('aria-current', 'page')
    open_secretary(page)
    target_id = seed_workspace_history(page, home)
    work = page.get_by_role('button', name='工作区', exact=True)
    header = page.locator('[data-sidebar-workspace-header]')
    tree = page.get_by_role('tree', name='会话')
    tasks = rail.get_by_role('button', name='事务', exact=True)
    logs = rail.get_by_role('button', name='日志', exact=True)
    rail_box = page.get_by_role('complementary', name='Alcor', exact=True)
    workspace_box = header.locator('xpath=ancestor::*[contains(@class,"_sidebarCol")][1]')
    expect(work).to_have_attribute('aria-expanded', 'true')
    tasks.click()
    application = page.locator('.alcor-desk')
    left, middle, right = [element.bounding_box() for element in [rail_box, workspace_box, application]]
    assert 0 <= left['x'] < 1 and left['x'] + left['width'] <= middle['x'] + 1, (left, middle)
    assert middle['x'] + middle['width'] <= right['x'] + 1, (middle, right)
    assert left['width'] < middle['width']
    bear = rail.get_by_role('button', name='新建 Alcor 对话').locator('img').bounding_box()
    logo = workspace_box.locator('[class$="_brandIdentity"]').bounding_box()
    assert bear and logo
    assert abs((bear['y'] + bear['height'] / 2) - (logo['y'] + logo['height'] / 2)) <= 1, (bear, logo)
    # Compare resolved host colors so a theme change cannot leave a flat strip beside the native gradient.
    for theme in ['dark', 'light']:
        page.emulate_media(color_scheme=theme)
        if theme == 'dark':
            expect(page.locator('body')).to_have_attribute('data-ds-dark-theme', '')
        else:
            expect(page.locator('body')).not_to_have_attribute('data-ds-dark-theme', '')
        paint = '(el) => [getComputedStyle(el).backgroundImage, getComputedStyle(el).backgroundColor]'
        assert rail_box.evaluate(paint) == workspace_box.evaluate(paint), theme
        expect(tasks).to_have_attribute('aria-current', 'page')
        assert tasks.evaluate('(el) => getComputedStyle(el).backgroundColor !== getComputedStyle(el).color')
        if theme == 'dark':
            page.screenshot(path=str(desktop.ARTIFACTS / 'alcor-left-rail-dark.png'), scale='css')
    page.screenshot(path=str(desktop.ARTIFACTS / 'alcor-left-rail-desktop.png'), scale='css')
    page.locator('[data-sidebar-toggle]:visible').first.click()
    expect(rail).to_be_in_viewport()
    heading = page.get_by_role('heading', name='事务', exact=True)
    opener, new_chat = check_collapsed_controls(page, rail_box, heading)
    for theme in ['dark', 'light']:
        page.emulate_media(color_scheme=theme)
        header_colors = heading.evaluate("""el => [
            getComputedStyle(el.closest('[class$="_centerCol"]')).borderBlockStartColor,
            getComputedStyle(el.closest('.alcor-app-header')).backgroundColor
        ]""")
        assert header_colors[0] == header_colors[1], (theme, header_colors)
    page.screenshot(path=str(desktop.ARTIFACTS / 'alcor-rail-collapsed.png'), scale='css')
    new_chat.click()
    expect(page.locator('[data-composer-input]')).to_be_visible()
    opener.click()
    expect(header).to_be_visible()
    list_area = page.locator('[data-sidebar-list-area]')
    def geometry():
        return list_area.evaluate('el=>({height:el.clientHeight, maxScrollTop:el.scrollHeight-el.clientHeight, scrollTop:el.scrollTop})')
    work.press('Space')
    expect(work).to_have_attribute('aria-expanded', 'false')
    expect(tree).to_be_hidden()
    for label in ['搜索会话', '视图选项', '添加工作区']:
        expect(header.get_by_role('button', name=label, exact=True)).to_be_in_viewport()

    page.reload()
    expect(work).to_have_attribute('aria-expanded', 'false')
    search = header.get_by_role('button', name='搜索会话', exact=True)
    for folded in (True, False):
        if work.get_attribute('aria-expanded') != str(not folded).lower():
            work.click()
        search.click()
        field = header.get_by_placeholder('搜索会话名称')
        field.fill('归档整理会话-00')
        expect(page.get_by_role('treeitem', name='归档整理会话-00')).to_be_visible()
        field.press('Escape')
    if work.get_attribute('aria-expanded') == 'false':
        work.click()
    expect(tree).to_be_visible()

    page.set_viewport_size({'width': 1130, 'height': 520})
    expect(tasks).to_be_visible()
    expect(logs).to_be_visible()
    expect(work).to_be_in_viewport()
    footer = page.locator('[class$="_footArea"]').get_by_role('button', name=re.compile('^(更多|账号菜单|More|Account menu)$')).last
    expect(footer).to_be_in_viewport()
    old_workspace = tree.get_by_role('treeitem', name='测试工作区-00', exact=True)
    scroll_to(page, header, old_workspace)
    expect(work).to_be_in_viewport()
    expect(footer).to_be_in_viewport()
    print('520px workspace after wheel:', geometry(), flush=True)
    page.screenshot(path=str(desktop.ARTIFACTS / 'sidebar-short-open.png'), scale='css')
    scroll_to(page, header, tree.get_by_role('treeitem', name=re.compile(r'^测试工作区-17')), delta=-2400)
    expect(work).to_be_in_viewport()

    scroll_to(page, header, old_workspace)
    if old_workspace.get_attribute('aria-expanded') == 'false':
        old_workspace.click()
    session_row = tree.locator(f'[data-row-key="session:{target_id}"]')
    scroll_to(page, header, session_row)
    expect(work).to_be_in_viewport()
    page.screenshot(path=str(desktop.ARTIFACTS / 'sidebar-short-scrolled.png'), scale='css')
    print('520px after wheel:', geometry(), flush=True)
    session_row.click()
    expect(session_row).to_have_attribute('aria-selected', 'true')

    page.set_viewport_size({'width': 720, 'height': 620})
    expect(rail).to_be_in_viewport()
    logs.click()
    expect(header).to_be_hidden()
    logs_heading = page.get_by_role('heading', name='运行日志', exact=True)
    opener, _ = check_collapsed_controls(page, rail_box, logs_heading)
    page.screenshot(path=str(desktop.ARTIFACTS / 'alcor-rail-drawer-closed.png'), scale='css')
    opener.click()
    expect(work).to_be_in_viewport()
    work.click()
    expect(tree).to_be_hidden()
    work.click()
    expect(tree).to_be_visible()
    page.screenshot(path=str(desktop.ARTIFACTS / 'alcor-left-rail-drawer.png'), scale='css')
    page.keyboard.press('Escape')
    expect(page.locator('[data-shortcut-modal="sidebar"][aria-modal="true"]')).to_have_count(0)
    tasks.click()
    expect(page.get_by_role('heading', name='事务', exact=True)).to_be_visible()
    page.set_viewport_size({'width': 1130, 'height': 690})
    desktop.rpc(page, 'pluginManager/setBundleEnabled', {'name': '@alcor/secretary', 'enabled': False})
    expect(rail).to_have_count(0)
    expect(tree).to_be_visible()
    desktop.rpc(page, 'pluginManager/setBundleEnabled', {'name': '@alcor/secretary', 'enabled': True})
    expect(rail).to_be_visible()
    expect(tree).to_be_visible()


def main():
    desktop.verify_release()
    desktop.ARTIFACTS.mkdir(parents=True, exist_ok=True)
    pack = Path(os.environ.get('STELLA_SECRETARY_REVIEW_PACK', desktop.PACK)).resolve(strict=True)
    with ThreadingHTTPServer(('127.0.0.1', 0), Provider) as server, fresh_test_home('alcor-sidebar-sections-') as temporary, sync_playwright() as playwright:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        home = Path(temporary)
        desktop.environment(home)
        profile = home / 'dsh/profiles/desktop'
        profile.mkdir(parents=True)
        initialize_fresh(temporary, home / 'dsh', profile)
        (profile / 'package.json').write_text(json.dumps({
            'name': 'alcor-sidebar-check', 'private': True,
            'dsh': {'profile': {'bundles': ['@deepseek-ai/dsh-base', '@deepseek-ai/dsh-web-app']}},
        }))
        (profile / 'cordis.patch.yml').write_text(f"""- id: agent-default-model
  config:
    provider: synthetic
    model: sidebar
- id: llm-pi-ai
  config:
    providers:
      synthetic:
        api: openai-completions
        apiKeyEnv: SIDEBAR_TEST_KEY
        baseURL: http://127.0.0.1:{server.server_port}/v1
        models:
          - id: sidebar
            name: Sidebar test
            contextWindow: 32000
""")
        credential = home / 'dsh/.credentials.yaml'
        credential.write_text('version: 1\nrefs:\n  SIDEBAR_TEST_KEY: synthetic-test-key\n')
        credential.chmod(0o600)
        desktop.native_cli(home, 'sidebar-install', 'add', str(pack), '--ignore-scripts')
        try:
            with desktop.desktop(playwright, home, 'sidebar-sections') as (page, errors):
                check_sidebar(page, home)
                assert not errors, errors
        finally:
            server.shutdown()
    print('PASS: sidebar disclosure, persistence, workspace search, short-window scrolling and selection')


if __name__ == '__main__':
    main()
