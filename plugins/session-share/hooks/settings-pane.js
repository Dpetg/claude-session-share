// session-share の設定画面 (/session-share-settings)。
// 共有する項目・プロジェクト・会話を一覧で見て、チェックを付け外しし、「保存」でまとめて反映する。
// 読み書きは scripts/ccshare.py の choices (状態を JSON で出す) と apply (変更を反映) に任せる。

const PANE = 'session-share-settings'
const PAGE = 15

// 画面の状態
let tab = 'items' // items | projects | sessions
let data = null // choices の結果
let loading = false
let busy = false
let status = null // { kind: 'ok' | 'error' | 'info', lines: [...] }
let pending = { items: {}, projects: {}, sessions: {} } // sessions は "キー\nID" -> 除外するか
let sessionKey = null // 会話タブで選んでいるプロジェクト
let sessions = {} // キー -> { total, sessions: [...] } / 'loading' / { error }
let filter = ''
let page = 0
let python = null // 動いた Python の呼び方

// ---------------------------------------------------------------- ccshare.py の呼び出し

// Windows では python3 / python が Microsoft Store への案内 (App Execution Alias) のことがあり、
// 実行すると「Python」などの短い文字だけを返して失敗する。そこで、先に小さなコードを実行して
// 本物の Python 3.8 以上だと確かめられたものだけを使う。
const PYTHONS = [['python3'], ['python'], ['py', '-3']]
const PROBE = 'import sys; print("ccshare-python", sys.version_info >= (3, 8))'

function clean(t) {
  return String(t || '').replace(/\0/g, '').trim()
}

async function findPython($, env) {
  const tried = []
  for (const py of PYTHONS) {
    let r
    try {
      r = await $.process.run([...py, '-c', PROBE], { env, timeoutMs: 30000 })
    } catch (err) {
      tried.push(py.join(' ') + ': ' + clean(err && err.message ? err.message : err).slice(0, 80))
      continue
    }
    const out = clean(r.stdout)
    if (r.exitCode === 0 && out.includes('ccshare-python True')) return py
    if (r.exitCode === 0 && out.includes('ccshare-python False')) tried.push(py.join(' ') + ': 3.8 より古い')
    else tried.push(py.join(' ') + ': ' + (clean(r.stderr) || out || '終了コード ' + r.exitCode).split('\n')[0].slice(0, 80))
  }
  throw new Error('Python 3.8 以上が見つかりません。インストールしてから開き直してください。(試したもの: ' + tried.join(' / ') + ')')
}

async function ccshare($, args, stdin) {
  const script = $.plugin.root + '/scripts/ccshare.py'
  const env = { PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' }
  if (!python) python = await findPython($, env)
  const init = { env, timeoutMs: 180000 }
  if (stdin !== undefined) init.stdin = stdin
  return await $.process.run([...python, script, ...args], init)
}

function errorText(r) {
  const t = clean(r.stderr) || clean(r.stdout)
  return t.replace(/^ccshare: /, '') || '終了コード ' + r.exitCode
}

async function load($) {
  loading = true
  $.ui.invalidate('ui.render')
  try {
    const r = await ccshare($, ['choices'])
    if (r.exitCode !== 0) throw new Error(errorText(r))
    data = JSON.parse(r.stdout)
    sessions = {}
    const linked = data.projects.filter((p) => p.root && !p.excluded)
    if (!sessionKey || !data.projects.some((p) => p.key === sessionKey)) {
      sessionKey = (linked[0] || data.projects[0] || {}).key || null
    }
  } catch (err) {
    status = { kind: 'error', lines: ['読み込めませんでした: ' + (err.message || err)] }
  }
  loading = false
  $.ui.invalidate('ui.render')
}

async function loadSessions($, key) {
  sessions[key] = 'loading'
  $.ui.invalidate('ui.render')
  try {
    const r = await ccshare($, ['choices', '--project', key, '--limit', '1000'])
    if (r.exitCode !== 0) throw new Error(errorText(r))
    sessions[key] = JSON.parse(r.stdout)
  } catch (err) {
    sessions[key] = { error: String(err.message || err) }
  }
  $.ui.invalidate('ui.render')
}

async function save($) {
  if (busy || changeCount() === 0) return
  busy = true
  status = { kind: 'info', lines: ['保存しています…'] }
  $.ui.invalidate('ui.render')
  const body = {
    items: pending.items,
    projects: pending.projects,
    sessions: Object.entries(pending.sessions).map(([k, v]) => {
      const [key, id] = k.split('\n')
      return { key, id, excluded: v }
    }),
  }
  try {
    const r = await ccshare($, ['apply', '-'], JSON.stringify(body))
    if (r.exitCode !== 0) throw new Error(errorText(r))
    pending = { items: {}, projects: {}, sessions: {} }
    status = { kind: 'ok', lines: ['保存しました。全デバイスに反映されます。', ...r.stdout.trim().split('\n').filter(Boolean)] }
    busy = false
    await load($)
    return
  } catch (err) {
    status = { kind: 'error', lines: ['保存できませんでした: ' + (err.message || err), '変更は残っています。'] }
  }
  busy = false
  $.ui.invalidate('ui.render')
}

// ---------------------------------------------------------------- 変更の管理

function changeCount() {
  return Object.keys(pending.items).length + Object.keys(pending.projects).length + Object.keys(pending.sessions).length
}

function removals() {
  return (
    Object.values(pending.items).filter((v) => !v).length +
    Object.values(pending.projects).filter((v) => v).length +
    Object.values(pending.sessions).filter((v) => v).length
  )
}

// 元の値に戻したら変更から外す
function setPending(group, key, value, original) {
  if (value === original) delete pending[group][key]
  else pending[group][key] = value
}

function shortKey(key) {
  const parts = key.split('/')
  return parts[parts.length - 1] || key
}

// ---------------------------------------------------------------- 画面

export function register(on) {
  on('session.start', async ($, e, next) => {
    await $.command.register({
      name: 'session-share-settings',
      description: 'session-share: 共有する項目・プロジェクト・会話を一覧で選ぶ設定画面を開く',
    })
    return next(e)
  })

  on('command.run', { command: 'session-share-settings' }, async ($) => {
    await $.ui.open({ id: PANE, title: 'session-share 設定', focus: true })
    status = null
    void load($)
    return {}
  })

  on('ui.render', { component: 'Pane' }, async ($, e, next) => {
    if (e.requestId !== PANE) return next(e)
    const { Box, Text, Button, Input, Select } = $.ui.resolve(e)
    const redraw = () => $.ui.invalidate('ui.render')
    const term = e.surface === 'terminal'
    const mark = (yes) => (term ? (yes ? '[x] ' : '[ ] ') : yes ? '☑ ' : '☐ ')
    const changedTag = (yes) => (yes ? [Text({ color: 'warning', children: ['  変更'] })] : [])

    const tabButton = (name, label, hotkey) =>
      Button({
        key: 'tab-' + name,
        label,
        hotkey,
        plain: true,
        dimColor: tab !== name,
        onPress: () => {
          tab = name
          redraw()
        },
      })

    const rows = []
    if (term && !e.props.isFocused) {
      rows.push(Text({ dimColor: true, children: ['Ctrl+X → Tab でこの画面を操作 (Tab で移動、Enter で切り替え、Esc で入力欄に戻る)'] }))
    }

    if (!data) {
      rows.push(Text({ dimColor: true, children: [loading ? '読み込み中…' : '共有の状態を読み込めませんでした。'] }))
    } else if (tab === 'items') {
      rows.push(Text({ dimColor: true, children: ['全デバイスで共通です。オフにした項目は共有先から削除します (手元のファイルは消えません)。'] }))
      for (const it of data.items) {
        const cur = it.name in pending.items ? pending.items[it.name] : it.on
        rows.push(
          Button({
            key: 'item-' + it.name,
            plain: true,
            onPress: () => {
              setPending('items', it.name, !cur, it.on)
              redraw()
            },
            children: [mark(cur) + it.name, Text({ dimColor: true, children: ['  ' + it.desc] }), ...changedTag(it.name in pending.items)],
          }),
        )
      }
      rows.push(Text({ dimColor: true, children: ['常に共有: ' + data.always_shared.join(', ')] }))
    } else if (tab === 'projects') {
      rows.push(Text({ dimColor: true, children: ['チェックを外したプロジェクトは同期しません。共有先からは削除しますが、各デバイスの手元の会話は残ります。'] }))
      if (!data.projects.length) {
        rows.push(Text({ children: ['まだプロジェクトがありません。プロジェクトのフォルダで /session-share:push を一度実行してください。'] }))
      }
      for (const p of data.projects) {
        const ex = p.key in pending.projects ? pending.projects[p.key] : p.excluded
        const where = p.root ? p.root : 'このデバイスではリンクしていません'
        rows.push(
          Button({
            key: 'project-' + p.key,
            plain: true,
            onPress: () => {
              setPending('projects', p.key, !ex, p.excluded)
              redraw()
            },
            children: [
              mark(!ex) + p.key,
              Text({ dimColor: true, children: ['  ' + where + ' · 共有先の会話 ' + p.shared + ' 件 (' + p.size + ')'] }),
              ...changedTag(p.key in pending.projects),
            ],
          }),
        )
      }
    } else {
      const choices = data.projects.filter((p) => !(p.key in pending.projects ? pending.projects[p.key] : p.excluded))
      if (!choices.length) {
        rows.push(Text({ children: ['同期しているプロジェクトがありません。'] }))
      } else {
        if (!choices.some((p) => p.key === sessionKey)) sessionKey = choices[0].key
        rows.push(
          Select({
            key: 'project',
            label: 'プロジェクト',
            value: sessionKey,
            options: choices.map((p) => ({ value: p.key, label: shortKey(p.key) + (p.root ? '' : ' (このデバイスにはなし)') })),
            onSelect: (value) => {
              sessionKey = value
              page = 0
              redraw()
            },
          }),
        )
        rows.push(
          Input({
            key: 'filter',
            label: '絞り込み',
            placeholder: '題名や ID の一部',
            value: filter,
            onInput: (value) => {
              filter = value
              page = 0
              redraw()
            },
            onSubmit: (value) => {
              filter = value
              page = 0
              redraw()
            },
          }),
        )
        const list = sessions[sessionKey]
        if (list === undefined) void loadSessions($, sessionKey)
        if (list === undefined || list === 'loading') {
          rows.push(Text({ dimColor: true, children: ['会話を読み込み中…'] }))
        } else if (list.error) {
          rows.push(Text({ color: 'error', children: ['会話を読み込めませんでした: ' + list.error] }))
        } else {
          const q = filter.trim().toLowerCase()
          const shown = list.sessions.filter((s) => !q || s.title.toLowerCase().includes(q) || s.id.includes(q))
          const pages = Math.max(1, Math.ceil(shown.length / PAGE))
          if (page >= pages) page = pages - 1
          if (!shown.length) rows.push(Text({ dimColor: true, children: [list.sessions.length ? '当てはまる会話はありません。' : '会話はありません。'] }))
          for (const s of shown.slice(page * PAGE, page * PAGE + PAGE)) {
            const k = sessionKey + '\n' + s.id
            const ex = k in pending.sessions ? pending.sessions[k] : s.excluded
            const where = [s.local ? 'このデバイス' : '', s.shared ? '共有先' : ''].filter(Boolean).join('・')
            rows.push(
              Button({
                key: 'session-' + s.id,
                plain: true,
                onPress: () => {
                  setPending('sessions', k, !ex, s.excluded)
                  redraw()
                },
                children: [
                  mark(!ex) + (s.title || '(題名なし)'),
                  Text({ dimColor: true, children: ['  ' + [s.last || '—', s.id.slice(0, 8), where, s.size].filter(Boolean).join(' · ')] }),
                  ...changedTag(k in pending.sessions),
                ],
              }),
            )
          }
          if (pages > 1) {
            rows.push(
              Box({
                flexDirection: 'row',
                columnGap: 2,
                children: [
                  Button({ key: 'prev', label: '前へ', hotkey: ',', onPress: () => { page = Math.max(0, page - 1); redraw() } }),
                  Text({ dimColor: true, children: [(page + 1) + ' / ' + pages + ' ページ (' + shown.length + ' 件)'] }),
                  Button({ key: 'next', label: '次へ', hotkey: '.', onPress: () => { page = Math.min(pages - 1, page + 1); redraw() } }),
                ],
              }),
            )
          }
        }
      }
    }

    const n = changeCount()
    const footer = n
      ? '未保存の変更 ' + n + ' 件' + (removals() ? ' (うち ' + removals() + ' 件は共有先から削除)' : '')
      : '変更はありません'

    return Box({
      flexDirection: 'column',
      rowGap: 1,
      children: [
        Box({
          flexDirection: 'row',
          columnGap: 3,
          children: [tabButton('items', '共有する項目', '1'), tabButton('projects', 'プロジェクト', '2'), tabButton('sessions', '会話', '3')],
        }),
        Box({ flexDirection: 'column', children: rows }),
        ...(status
          ? [Box({
              flexDirection: 'column',
              children: status.lines.map((l, i) => {
                if (status.kind === 'error') return Text({ color: 'error', children: [l] })
                if (status.kind === 'ok' && i === 0) return Text({ color: 'success', children: [l] })
                return Text({ dimColor: i > 0, children: [l] })
              }),
            })]
          : []),
        Box({
          flexDirection: 'row',
          columnGap: 2,
          children: [
            Button({ key: 'save', label: busy ? '保存中…' : '保存', hotkey: 's', variant: 'primary', onPress: () => save($) }),
            Button({
              key: 'reset',
              label: '取り消し',
              hotkey: 'u',
              onPress: () => {
                pending = { items: {}, projects: {}, sessions: {} }
                status = null
                redraw()
              },
            }),
            Button({ key: 'reload', label: '再読み込み', hotkey: 'r', onPress: () => { status = null; void load($) } }),
            n ? Text({ color: 'warning', children: [footer] }) : Text({ dimColor: true, children: [footer] }),
          ],
        }),
      ],
    })
  })
}
