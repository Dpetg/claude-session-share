import { expect, test } from 'claude-code/testing'

// 設定画面 (/session-share-settings) の通しテスト。ccshare.py の代わりに process.run の答えを用意する

const STATE = {
  device: 'devA',
  always_shared: ['settings.json', 'CLAUDE.md'],
  items: [
    { name: 'plans', on: true, desc: 'プランモードのプラン' },
    { name: 'file-history', on: false, desc: '編集前のスナップショット' },
    { name: 'mcp', on: false, desc: 'MCP サーバの設定' },
  ],
  projects: [
    { key: 'example.com/me/demo', root: '/w/demo', excluded: false, shared: 2, size: '1 KB', excluded_sessions: 0 },
    { key: 'example.com/me/notes', root: null, excluded: true, shared: 0, size: '0 B', excluded_sessions: 0 },
  ],
}
const SESSIONS = {
  key: 'example.com/me/demo',
  root: '/w/demo',
  total: 2,
  sessions: [
    { id: 's2-aaaaaaaa', title: '請求データの取り込み', last: '2026-12-02 10:00', local: true, shared: true, excluded: false, size: '1 KB' },
    { id: 's1-bbbbbbbb', title: '見積書の改修', last: '2026-12-01 10:00', local: true, shared: false, excluded: true, size: '2 KB' },
  ],
}

const PANE = {
  plugin: 'session-share',
  component: 'Pane',
  requestId: 'session-share-settings',
  viewport: { columns: 120, rows: 40 },
  props: { title: 'session-share 設定', isFocused: true, bodyColumns: 100, placement: 'inline', scroll: { offset: 0, bodyRows: 30 }, view: {} },
} as const

const tick = () => new Promise((r) => setTimeout(r, 20))

function stubs(on: any, calls: { argv: readonly string[]; stdin?: string }[], applyResult = { exitCode: 0, stdout: 'mcp を共有します。\n', stderr: '' }) {
  on('session.start', () => ({ cwd: '/w/demo' }))
  on('command.register', () => ({ value: undefined }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('process.run', ($: any, e: any) => {
    calls.push({ argv: e.argv, stdin: e.init?.stdin })
    const args = e.argv.slice(e.argv.findIndex((a: string) => a.endsWith('ccshare.py')) + 1)
    if (args[0] === 'apply') return { value: applyResult }
    const out = args.includes('--project') ? SESSIONS : STATE
    return { value: { exitCode: 0, stdout: JSON.stringify(out), stderr: '' } }
  })
}

test('項目・プロジェクト・会話を切り替えて、まとめて保存する', async ($, on) => {
  const calls: { argv: readonly string[]; stdin?: string }[] = []
  stubs(on, calls)
  await $.session.start({ surface: 'desktop', isInteractive: true, cwd: '/w/demo' })
  await $.command.run({ command: 'session-share-settings', args: '' })
  await tick()

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...PANE, surface })
    expect(await ui.find({ key: 'item-plans' })).toBeDefined()
    await ui.unmount()
  }
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'item-mcp' })
  await ui.press({ key: 'item-mcp' }) // 元に戻すと変更から外れる
  await ui.press({ key: 'item-file-history' })
  expect(await ui.find({ type: 'Text', text: /未保存の変更 1 件/ })).toBeDefined()

  await ui.press({ key: 'tab-projects' })
  await ui.press({ key: 'project-example.com/me/notes' })

  await ui.press({ key: 'tab-sessions' })
  await tick()
  await ui.press({ key: 'tab-sessions' })
  expect(await ui.find({ key: 'session-s2-aaaaaaaa' })).toBeDefined()
  await ui.input({ key: 'filter', text: '見積', kind: 'change' })
  expect(await ui.find({ key: 'session-s2-aaaaaaaa' })).toBeUndefined()
  await ui.press({ key: 'session-s1-bbbbbbbb' })
  expect(await ui.find({ type: 'Text', text: '未保存の変更 3 件' })).toBeDefined()

  await ui.press({ key: 'save' })
  await tick()
  const apply = calls.find((c) => c.argv.includes('apply'))
  expect(apply).toBeDefined()
  expect(JSON.parse(apply!.stdin!)).toEqual({
    items: { 'file-history': true },
    projects: { 'example.com/me/notes': false },
    sessions: [{ key: 'example.com/me/demo', id: 's1-bbbbbbbb', excluded: false }],
  })
  await ui.press({ key: 'tab-items' })
  expect(await ui.find({ type: 'Text', text: '保存しました。全デバイスに反映されます。' })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '変更はありません' })).toBeDefined()
})

test('保存に失敗したら理由を出し、変更を残す', async ($, on) => {
  const calls: { argv: readonly string[]; stdin?: string }[] = []
  stubs(on, calls, { exitCode: 1, stdout: '', stderr: 'ccshare: settings.json は既定の共有項目なので外せません。' })
  await $.session.start({ surface: 'desktop', isInteractive: true, cwd: '/w/demo' })
  await $.command.run({ command: 'session-share-settings', args: '' })
  await tick()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'item-plans' })
  expect(await ui.find({ type: 'Text', text: '未保存の変更 1 件 (うち 1 件は共有先から削除)' })).toBeDefined()
  await ui.press({ key: 'save' })
  await tick()
  expect(await ui.find({ type: 'Text', text: /保存できませんでした: settings.json は既定の共有項目なので外せません。/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /未保存の変更 1 件/ })).toBeDefined()
})
