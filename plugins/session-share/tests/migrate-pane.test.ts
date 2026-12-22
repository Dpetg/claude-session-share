import { expect, test } from 'claude-code/testing'

// 移行用の画面: 旧名の設定画面を開いたまま /reload-plugins すると、自動で session-sync に切り替え、反映ボタンを出す

const PANE = {
  plugin: 'session-share',
  component: 'Pane',
  requestId: 'session-share-settings',
  viewport: { columns: 120, rows: 40 },
  props: { title: 'session-share 設定', isFocused: true, bodyColumns: 100, placement: 'inline', scroll: { offset: 0, bodyRows: 30 }, view: {} },
} as const
const tick = () => new Promise((r) => setTimeout(r, 20))

function stubs(on: any, calls: string[][], result: unknown) {
  on('session.start', () => ({ cwd: '/w' }))
  on('command.register', () => ({ value: undefined }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('process.run', async ($: any, e: any) => {
    calls.push([...e.argv])
    if (e.argv.includes('-c')) return { value: { exitCode: 0, stdout: 'ccshare-python True\n', stderr: '' } }
    return { value: { exitCode: 0, stdout: JSON.stringify(result) + '\n', stderr: '' } }
  })
}

test('開いていた旧名の画面で、自動で session-sync に切り替えて、反映できる', async ($, on) => {
  const calls: string[][] = []
  const reloads: string[] = []
  stubs(on, calls, { ok: true, done: ['session-sync@claude-session-share (user)'], message: 'session-sync に切り替えました。' })
  on('command.run', { command: 'reload-plugins' }, ($: any, e: any) => {
    reloads.push(e.command)
    return { text: 'Reloaded' }
  })
  await $.session.start({ surface: 'desktop', isInteractive: true, cwd: '/w' })
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await tick()
  expect(calls.some((a) => a[a.length - 2].endsWith('migrate.py') && a[a.length - 1] === '--json')).toBe(true)
  expect(await ui.find({ type: 'Text', text: 'session-sync に切り替えました。' })).toBeDefined()
  await ui.press({ key: 'reload' })
  await tick()
  expect(reloads).toEqual(['reload-plugins'])
  const band = await $.ui.mount({ plugin: 'session-share', component: 'AbovePrompt', surface: 'desktop', viewport: { columns: 120, rows: 40 }, props: { hasSurvey: false } } as any)
  expect(await band.find({ key: 'open-migrate' })).toBeDefined()
})

test('切り替えられなければ、理由と手で行う手順を出し、もう一度試せる', async ($, on) => {
  const calls: string[][] = []
  stubs(on, calls, { ok: false, done: [], message: 'session-sync@x を入れられませんでした: offline', manual: ['  claude plugin install session-sync@x --scope user'] })
  await $.session.start({ surface: 'terminal', isInteractive: true, cwd: '/w' })
  await $.command.run({ command: 'session-share-settings', args: '' })
  await tick()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: /入れられませんでした/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: '  claude plugin install session-sync@x --scope user' })).toBeDefined()
  expect(await ui.find({ key: 'reload' })).toBeUndefined()
  await ui.press({ key: 'retry' })
  await tick()
  expect(calls.filter((a) => a[a.length - 2].endsWith('migrate.py')).length).toBe(2)
})
