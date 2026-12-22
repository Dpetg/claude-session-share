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
// projects: キー -> 'all' | 'none'、sessions: "キー\nID" -> 共有するか、
// pull: キー -> { root, all, sessions: { ID: true } } (このデバイスに取り込む)
const EMPTY = () => ({ items: {}, projects: {}, sessions: {}, pull: {} })
let pending = EMPTY()
let pullKey = null // 取り込みタブで選んでいるプロジェクト
let sessionKey = null // 会話タブで選んでいるプロジェクト
let sessions = {} // キー -> { total, sessions: [...] } / 'loading' / { error }
let filter = ''
let page = 0
let python = null // 動いた Python の呼び方
let sessionCwd = null // この会話のフォルダ
let badge = null // この会話を共有しているか (ccshare shared の結果)。入力欄の右に印を出す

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

async function ccshare($, args, stdin, timeoutMs = 180000) {
  const script = $.plugin.root + '/scripts/ccshare.py'
  const env = { PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' }
  if (!python) python = await findPython($, env)
  const init = { env, timeoutMs }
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

async function openSettings($) {
  await $.ui.open({ id: PANE, title: 'session-share 設定', focus: true })
  status = null
  void load($)
}

// この会話を共有しているかの印 (アプリ左側の一覧には出せないので、入力欄の上の帯に出す)
function badgeText(Text) {
  if (!badge) return []
  if (!badge.setup) return [Text({ dimColor: true, children: ['未設定 (/session-share:setup)'] })]
  if (badge.on) return [Text({ color: 'success', children: [badge.stored ? '● この会話は共有済み' : '● この会話は共有予定'] })]
  return [Text({ dimColor: true, children: ['○ この会話は共有なし'] })]
}

async function refreshBadge($) {
  try {
    const sid = await $.session.id()
    const args = ['shared', '--session', sid]
    if (sessionCwd) args.push('--project', sessionCwd)
    const r = await ccshare($, args, undefined, 30000)
    badge = r.exitCode === 0 ? JSON.parse(r.stdout) : null
  } catch (err) {
    badge = null
  }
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
  status = null
  $.ui.invalidate('ui.render')
  const sessionChanges = Object.entries(pending.sessions).map(([k, v]) => {
    const [key, id] = k.split('\n')
    return { key, id, share: v }
  })
  // まだリンクしていないプロジェクトは、このデバイスでのフォルダも渡す
  const roots = {}
  for (const key of [...Object.keys(pending.projects), ...sessionChanges.map((c) => c.key)]) {
    const p = project(key)
    if (p && p.root) roots[key] = p.root
  }
  const pull = Object.entries(pending.pull).map(([key, v]) => {
    const p = project(key)
    const out = { key, sessions: Object.keys(v.sessions) }
    if (v.all !== undefined) out.all = v.all
    if (p && !p.pull) out.root = v.root !== undefined ? v.root : p.root || p.suggest
    return out
  })
  const body = { items: pending.items, projects: pending.projects, sessions: sessionChanges, roots, pull }
  try {
    // 新しく共有したプロジェクトはその場で送るので、時間がかかることがある
    const r = await ccshare($, ['apply', '-'], JSON.stringify(body), 600000)
    if (r.exitCode !== 0) throw new Error(errorText(r))
    pending = EMPTY()
    status = { kind: 'ok', lines: ['保存しました。共有の設定は全デバイスに反映されます。', ...r.stdout.trim().split('\n').filter(Boolean)] }
    busy = false
    void refreshBadge($)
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
  return (
    Object.keys(pending.items).length + Object.keys(pending.projects).length + Object.keys(pending.sessions).length +
    Object.values(pending.pull).reduce((n, v) => n + Object.keys(v.sessions).length + (v.all !== undefined ? 1 : 0), 0)
  )
}

function pullEntry(key) {
  if (!pending.pull[key]) pending.pull[key] = { root: undefined, all: undefined, sessions: {} }
  return pending.pull[key]
}

// 何も変えていない取り込みの指定は消す (フォルダだけ書き換えたものも、選ぶまでは変更に数えない)
function tidyPull(key) {
  const v = pending.pull[key]
  if (v && v.all === undefined && !Object.keys(v.sessions).length && v.root === undefined) delete pending.pull[key]
}

function removals() {
  return (
    Object.values(pending.items).filter((v) => !v).length +
    Object.values(pending.projects).filter((v) => v === 'none').length +
    Object.values(pending.sessions).filter((v) => !v).length
  )
}

function project(key) {
  return data ? data.projects.find((p) => p.key === key) : undefined
}

// 保存前の変更も含めた、プロジェクトの共有のしかた: all / some / none
function projectMode(p) {
  const m = pending.projects[p.key] || p.mode
  if (m === 'none' && Object.entries(pending.sessions).some(([k, v]) => v && k.startsWith(p.key + '\n'))) return 'some'
  return m
}

// 会話を個別に切り替える前の状態 (プロジェクトの切り替えを反映したもの)
function sessionBase(p, s) {
  const m = pending.projects[p.key] || p.mode
  if (m === 'all') return !s.excluded
  if (m === 'some') return s.on
  return false
}

function setProject(p, mode) {
  setPending('projects', p.key, mode, p.mode)
  for (const k of Object.keys(pending.sessions)) if (k.startsWith(p.key + '\n')) delete pending.sessions[k]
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
    const r = await next(e)
    sessionCwd = (r && r.cwd) || e.cwd || null
    void refreshBadge($)
    return r
  })



  on('command.run', { command: 'session-share-settings' }, async ($) => {
    await openSettings($)
    return {}
  })

  // 入力欄の上の帯: この会話の共有の状態と、設定画面を開くボタン (コマンドを打たずに開ける)
  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    if (e.props.hasSurvey) return next(e)
    const { Box, Text, Button } = $.ui.resolve(e)
    return Box({
      flexDirection: 'row',
      columnGap: 2,
      children: [
        Text({ dimColor: true, children: ['session-share'] }),
        ...badgeText(Text),
        Button({ key: 'open-settings', label: '共有の設定を開く', onPress: () => { void openSettings($) } }),
      ],
    })
  })

  // 会話の上で右クリックしたときのメニュー (デスクトップアプリ)
  on('ui.render', { component: 'ContextMenu' }, async ($, e, next) => {
    const { Button, Text } = $.ui.resolve(e)
    return Button({
      key: 'open-settings',
      onPress: () => { void openSettings($) },
      children: ['session-share の設定を開く', Text({ dimColor: true, children: ['共有する会話や、取り込む会話を選ぶ'] })],
    })
  })

  on('ui.render', { component: 'Pane' }, async ($, e, next) => {
    if (e.requestId !== PANE) return next(e)
    const { Box, Text, Button, Input, Select, Progress } = $.ui.resolve(e)
    const redraw = () => $.ui.invalidate('ui.render')
    const term = e.surface === 'terminal'
    const mark = (yes) => (term ? (yes ? '[x] ' : '[ ] ') : yes ? '☑ ' : '☐ ')
    const modeMark = (m) => (m === 'some' ? (term ? '[-] ' : '◩ ') : mark(m === 'all'))
    const MODE_LABEL = { all: 'すべての会話を共有', some: '選んだ会話だけ共有', none: '共有していません' }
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

    if (data && loading && !busy) rows.push(Progress({ label: '読み込み直しています…' }))
    if (!data) {
      rows.push(loading ? Progress({ label: '共有の状態を読み込んでいます…' }) : Text({ dimColor: true, children: ['共有の状態を読み込めませんでした。'] }))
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
      rows.push(Text({ dimColor: true, children: ['このデバイスのプロジェクトは、まだ共有していないものも並びます。チェックを付けると、すべての会話を共有します (保存した時にこのデバイスから送ります)。一部の会話だけを共有するときは「会話」タブで選んでください。チェックを外すと共有先から削除します。手元の会話は残ります。'] }))
      if (!data.projects.length) {
        rows.push(Text({ children: ['このデバイスで Claude Code を使ったプロジェクトが見つかりません。'] }))
      }
      for (const p of data.projects) {
        const m = projectMode(p)
        const where = p.root ? p.root + ' · このデバイスの会話 ' + p.local + ' 件' : 'このデバイスにはありません'
        rows.push(
          Button({
            key: 'project-' + p.key,
            plain: true,
            onPress: () => {
              setProject(p, m === 'all' ? 'none' : 'all')
              redraw()
            },
            children: [
              modeMark(m) + p.key,
              Text({ dimColor: true, children: ['  ' + MODE_LABEL[m] + ' · ' + where + ' · 共有先 ' + p.shared + ' 件 (' + p.size + ')'] }),
              ...changedTag(p.key in pending.projects),
            ],
          }),
        )
      }
    } else if (tab === 'pull') {
      const stored = data.projects.filter((p) => Object.keys(p.devices || {}).length)
      rows.push(Text({ dimColor: true, children: ['共有先にあるプロジェクトと会話を、このデバイスに取り込みます。取り込み済みの会話は、pull のたびに新しい内容に更新します。まだ取り込んでいない会話は、チェックを付けたものだけを取り込みます。'] }))
      if (!stored.length) {
        rows.push(Text({ children: ['共有先にプロジェクトがありません。ほかのデバイスで共有すると、ここに並びます。'] }))
      } else {
        if (!stored.some((p) => p.key === pullKey)) pullKey = (stored.find((p) => !p.pull) || stored[0]).key
        const p = project(pullKey)
        const pe = pending.pull[p.key]
        const linked = !!p.pull
        const allOn = pe && pe.all !== undefined ? pe.all : p.pull === 'all'
        rows.push(
          Select({
            key: 'pull-project',
            label: 'プロジェクト',
            value: pullKey,
            options: stored.map((q) => ({
              value: q.key,
              label: shortKey(q.key) + ' (' + (q.pull ? 'このデバイスに取り込み済み' : 'まだ取り込んでいません') + ')',
            })),
            onSelect: (value) => {
              pullKey = value
              page = 0
              redraw()
            },
          }),
        )
        rows.push(Text({ dimColor: true, children: ['各デバイスのフォルダ:'] }))
        for (const [d, path] of Object.entries(p.devices)) rows.push(Text({ dimColor: true, children: ['  ' + d + ': ' + path] }))
        if (linked) {
          rows.push(Text({ children: ['このデバイスのフォルダ: ' + p.root] }))
        } else {
          const cur = pe && pe.root !== undefined ? pe.root : p.root || p.suggest || ''
          rows.push(
            Input({
              key: 'pull-root',
              label: 'このデバイスのフォルダ',
              placeholder: '取り込み先のフォルダ (無ければ作ります)',
              value: cur,
              onInput: (value) => {
                pullEntry(p.key).root = value
                redraw()
              },
              onSubmit: (value) => {
                pullEntry(p.key).root = value
                redraw()
              },
            }),
          )
          rows.push(Text({ dimColor: true, children: ['同じ名前のフォルダが無くても、ここで決めたフォルダに取り込みます。会話の中のパスもこのフォルダに合わせます。'] }))
        }
        rows.push(
          Button({
            key: 'pull-all',
            plain: true,
            onPress: () => {
              const e2 = pullEntry(p.key)
              const want = !allOn
              e2.all = want === (p.pull === 'all') && linked ? undefined : want
              tidyPull(p.key)
              redraw()
            },
            children: [mark(allOn) + '新しい会話もすべて自動で取り込む', ...changedTag(!!pe && pe.all !== undefined)],
          }),
        )
        const list = sessions[p.key]
        if (list === undefined) void loadSessions($, p.key)
        if (list === undefined || list === 'loading') {
          rows.push(Progress({ label: '会話を読み込んでいます…' }))
        } else if (list.error) {
          rows.push(Text({ color: 'error', children: ['会話を読み込めませんでした: ' + list.error] }))
        } else {
          const shown = list.sessions.filter((x) => x.shared || x.local)
          const pages = Math.max(1, Math.ceil(shown.length / PAGE))
          if (page >= pages) page = pages - 1
          if (!shown.length) rows.push(Text({ dimColor: true, children: ['共有先に会話はありません。'] }))
          for (const x of shown.slice(page * PAGE, page * PAGE + PAGE)) {
            const picked = !!(pe && pe.sessions[x.id])
            const yes = x.local || x.pick || allOn || picked
            const note = x.local ? 'このデバイスに取り込み済み (更新します)' : allOn ? '自動で取り込みます' : x.pick ? '取り込む会話に選んでいます' : ''
            rows.push(
              Button({
                key: 'pull-' + x.id,
                plain: true,
                onPress: () => {
                  if (x.local || x.pick || allOn) return
                  const e2 = pullEntry(p.key)
                  if (picked) delete e2.sessions[x.id]
                  else e2.sessions[x.id] = true
                  tidyPull(p.key)
                  redraw()
                },
                children: [
                  mark(yes) + (x.title || '(題名なし)'),
                  Text({ dimColor: true, children: ['  ' + [x.last || '—', x.id.slice(0, 8), x.size, note].filter(Boolean).join(' · ')] }),
                  ...changedTag(picked),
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
    } else {
      const choices = data.projects
      if (!choices.length) {
        rows.push(Text({ children: ['プロジェクトがありません。'] }))
      } else {
        if (!choices.some((p) => p.key === sessionKey)) sessionKey = choices[0].key
        rows.push(
          Select({
            key: 'project',
            label: 'プロジェクト',
            value: sessionKey,
            options: choices.map((p) => ({ value: p.key, label: shortKey(p.key) + ' (' + MODE_LABEL[projectMode(p)] + (p.root ? '' : '・このデバイスにはなし') + ')' })),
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
          rows.push(Progress({ label: '会話を読み込んでいます…' }))
        } else if (list.error) {
          rows.push(Text({ color: 'error', children: ['会話を読み込めませんでした: ' + list.error] }))
        } else {
          const p = project(sessionKey)
          rows.push(Text({ dimColor: true, children: [projectMode(p) === 'all'
            ? 'このプロジェクトはすべての会話を共有しています。チェックを外した会話は共有しません。'
            : 'チェックを付けた会話だけを共有します。保存した時にこのデバイスから送ります。'] }))
          const q = filter.trim().toLowerCase()
          const shown = list.sessions.filter((s) => !q || s.title.toLowerCase().includes(q) || s.id.includes(q))
          const pages = Math.max(1, Math.ceil(shown.length / PAGE))
          if (page >= pages) page = pages - 1
          if (!shown.length) rows.push(Text({ dimColor: true, children: [list.sessions.length ? '当てはまる会話はありません。' : '会話はありません。'] }))
          for (const s of shown.slice(page * PAGE, page * PAGE + PAGE)) {
            const k = sessionKey + '\n' + s.id
            const base = sessionBase(p, s)
            const cur = k in pending.sessions ? pending.sessions[k] : base
            const where = [s.local ? 'このデバイス' : '', s.shared ? '共有先' : ''].filter(Boolean).join('・')
            rows.push(
              Button({
                key: 'session-' + s.id,
                plain: true,
                onPress: () => {
                  setPending('sessions', k, !cur, base)
                  redraw()
                },
                children: [
                  mark(cur) + (s.title || '(題名なし)'),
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
          children: [tabButton('items', '共有する項目', '1'), tabButton('projects', 'プロジェクト', '2'), tabButton('sessions', '会話', '3'), tabButton('pull', '取り込み', '4')],
        }),
        Box({ flexDirection: 'column', children: rows }),
        ...(busy
          ? [Progress({ label: '保存しています… (新しく共有したものは、このデバイスから送っています)' })]
          : status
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
            Button({ key: 'save', label: busy ? '保存中…' : '保存', hotkey: 's', variant: 'primary', onPress: () => { void save($) } }),
            Button({
              key: 'reset',
              label: '取り消し',
              hotkey: 'u',
              onPress: () => {
                pending = EMPTY()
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
