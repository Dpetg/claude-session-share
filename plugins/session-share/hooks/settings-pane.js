// session-share → session-sync の移行用の画面。
// 旧名の設定画面 (/session-share-settings) から「更新する」→「今すぐ反映する」と進むと、この画面に入れ替わる。
// ここで session-sync を入れて session-share を外し (scripts/migrate.py)、もう一度反映すると、
// 同じ画面が session-sync の設定画面になる (session-sync はこの画面の名前も受け持つ)。

const PANE = 'session-share-settings'

let python = null
let state = null // null (まだ) | 'busy' | migrate.py --json の結果 | { ok: false, message }

const PYTHONS = [['python3'], ['python'], ['py', '-3']]
const PROBE = 'import sys; print("ccshare-python", sys.version_info >= (3, 8))'

async function findPython($, env) {
  for (const py of PYTHONS) {
    try {
      const r = await $.process.run([...py, '-c', PROBE], { env, timeoutMs: 30000 })
      if (r.exitCode === 0 && String(r.stdout).includes('ccshare-python True')) return py
    } catch (err) {
      // 次を試す
    }
  }
  throw new Error('Python 3.8 以上が見つかりません。')
}

async function migrate($) {
  if (state === 'busy') return
  state = 'busy'
  $.ui.invalidate('ui.render')
  try {
    const env = { PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' }
    if (!python) python = await findPython($, env)
    const r = await $.process.run([...python, $.plugin.root + '/scripts/migrate.py', '--json'], { env, timeoutMs: 600000 })
    state = JSON.parse(String(r.stdout).trim().split('\n').pop())
  } catch (err) {
    state = { ok: false, message: String(err.message || err) }
  }
  $.ui.invalidate('ui.render')
}

async function reload($) {
  try {
    await $.command.run({ command: 'reload-plugins' })
  } catch (err) {
    state = { ...state, message: (state && state.message) + '\n自動で反映できませんでした。入力欄で /reload-plugins と打つか、アプリを開き直してください。' }
    $.ui.invalidate('ui.render')
  }
}

async function open($) {
  await $.ui.open({ id: PANE, title: 'session-share → session-sync', focus: true })
  if (state === null || (state !== 'busy' && !state.ok)) void migrate($)
}

export function register(on) {
  on('session.start', async ($, e, next) => {
    await $.command.register({
      name: 'session-share-settings',
      description: 'session-share は session-sync に名前が変わりました。session-sync に切り替える',
    })
    return next(e)
  })

  on('command.run', { command: 'session-share-settings' }, async ($) => {
    await open($)
    return {}
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    if (e.props.hasSurvey) return next(e)
    const { Box, Text, Button } = $.ui.resolve(e)
    return Box({
      flexDirection: 'row',
      columnGap: 2,
      children: [
        Text({ color: 'warning', children: ['session-share は session-sync に名前が変わりました'] }),
        Button({ key: 'open-migrate', label: 'session-sync に切り替える', onPress: () => { void open($) } }),
      ],
    })
  })

  on('ui.render', { component: 'Pane' }, async ($, e, next) => {
    if (e.requestId !== PANE) return next(e)
    const { Box, Text, Button, Progress } = $.ui.resolve(e)
    // 旧名の画面を開いたまま /reload-plugins したとき: そのまま切り替えを始める
    if (state === null) void migrate($)
    const rows = [Text({ bold: true, children: ['session-share は session-sync に名前が変わりました'] })]
    if (state === null || state === 'busy') {
      rows.push(Progress({ label: 'session-sync に切り替えています… (claude plugin install / uninstall)' }))
    } else {
      for (const l of String(state.message || '').split('\n')) rows.push(Text({ color: state.ok ? 'success' : 'error', children: [l] }))
      if (state.ok) {
        rows.push(Box({ flexDirection: 'row', columnGap: 2, children: [
          Button({ key: 'reload', label: '今すぐ反映する', variant: 'primary', onPress: () => { void reload($) } }),
          Text({ dimColor: true, children: ['入力欄で /reload-plugins と打つのと同じです。この画面が session-sync の設定画面になります。'] }),
        ] }))
        rows.push(Text({ dimColor: true, children: ['これからのコマンドは /session-sync:… 、設定画面は /session-sync-settings です。'] }))
      } else {
        if (state.manual && state.manual.length) {
          rows.push(Text({ children: ['ターミナル (Windows は PowerShell) で次を実行してから、アプリを開き直してください:'] }))
          for (const l of state.manual) rows.push(Text({ children: [l] }))
        }
        rows.push(Button({ key: 'retry', label: 'もう一度試す', onPress: () => { void migrate($) } }))
      }
    }
    return Box({ flexDirection: 'column', rowGap: 1, children: rows })
  })
}
