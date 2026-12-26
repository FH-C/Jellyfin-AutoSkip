/** Load the built federation assets in Chrome, with the host and API isolated on loopback. */
import assert from 'node:assert/strict'
import { readFile, readdir } from 'node:fs/promises'
import { createServer } from 'node:http'
import { after, before, test } from 'node:test'
import { chromium } from 'playwright-core'

const dist = new URL('../../plugins.v3/moviecollection/dist/assets/', import.meta.url)
let server, origin, browser

before(async () => {
  const files = new Map()
  for (const name of await readdir(dist)) {
    if (/\.(js|css)$/.test(name)) files.set('/assets/' + name, await readFile(new URL(name, dist)))
  }
  assert(files.has('/assets/remoteEntry.js'), 'Run npm run build first')
  files.set('/vue.js', await readFile(new URL('./node_modules/vue/dist/vue.esm-browser.js', import.meta.url)))
  files.set('/', '<!doctype html><meta charset="utf-8"><style>body{margin:0}</style><div id="app"></div>')
  files.set('/cover.svg', '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="150"><rect width="100" height="150" fill="teal"/></svg>')
  server = createServer((req, res) => {
    const data = files.get(req.url)
    if (!data) return res.writeHead(404).end()
    const mime = { js: 'text/javascript', css: 'text/css', svg: 'image/svg+xml' }
    res.writeHead(200, { 'Content-Type': mime[req.url.split('.').at(-1)] || 'text/html' }).end(data)
  })
  await new Promise((resolve, reject) => server.on('error', reject).listen(0, '127.0.0.1', resolve))
  origin = 'http://127.0.0.1:' + server.address().port
  browser = await chromium.launch(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: 'chrome' })
})

after(async () => {
  await browser?.close()
  server?.close()
})

async function mount(t, component, width) {
  const page = await browser.newPage({ viewport: { width, height: 880 }, colorScheme: width < 500 ? 'dark' : 'light' })
  const errors = []
  page.setDefaultTimeout(5000)
  page.on('pageerror', e => errors.push(e.message))
  await page.route('**/*', route => {
    if (new URL(route.request().url()).origin === origin) return route.continue()
    errors.push('Unexpected external request')
    return route.abort()
  })
  t.after(async () => {
    await page.close()
    assert.deepEqual(errors, [])
  })
  await page.goto(origin)
  await page.evaluate(async component => {
    const vue = await import('/vue.js')
    const remote = await import('/assets/remoteEntry.js')
    remote.init({ vue: { [vue.version]: { get: () => () => vue } } })
    const view = (await remote.get('./' + component))()
    const cover = location.origin + '/cover.svg'
    function series(id, name, labels, extra = {}) {
      const movies = labels.map((status, i) => ({
        id: id * 10 + i + 1, title: name + ' ' + (i + 1), original: 'Film ' + id + '-' + i,
        date: status === '日期待定' ? '' : status === '未上映' ? '2099-12-01' : '2020-01-0' + (i + 1),
        status, poster: cover, owned: status === '已收录', available: status === '可订阅',
        ignored: status === '已忽略', held: false, auto_reason: '', reasons: [status],
        versions: status === '已收录' ? [i === 2 ? 'STRM（未验证播放）' : '本地 · 电影库'] : [],
      }))
      const total = labels.filter(label => !['未上映', '日期待定'].includes(label)).length
      const owned = movies.filter(m => m.owned).length
      return { id, name, movies, poster: cover, owned, total, missing: total - owned,
        available: movies.filter(m => m.available).length, complete: owned === total,
        ignored: false, review: false, follow: false, automatic: false, synced: false, ...extra }
    }
    const entries = [
      series(1, '远航', ['已收录','已收录','已收录','已订阅','可订阅','已忽略','未上映','日期待定']),
      series(2, '星港', ['已收录','可订阅','可订阅']),
      series(3, '晴川', ['已收录','已收录']),
      series(4, '回望', ['已收录','可订阅']),
    ]
    const snapshot = { enabled: true, auto: true, sync: true, results: [],
      report: { series: entries, time: '2026-01-01 10:00', total: 7, cache: 5,
        issues: [{ item: 'jf1', title: '未识别电影', reason: '缺少 TMDB ID' }] } }
    const clone = obj => JSON.parse(JSON.stringify(obj))
    const events = window.events = []
    const posts = window.posts = []
    let scanning = false
    const api = {
      async get(path, config) {
        if (path === 'plugin/MovieCollection/libraries' && typeof config?.params?.server === 'string') {
          return { libraries: { a: '本地电影', b: '远程电影' } }
        }
        if (path !== 'plugin/MovieCollection/state') throw new Error('Wrong GET path')
        const busy = scanning
        scanning = false
        return clone({ ...snapshot, busy })
      },
      async post(path, body) {
        if (path !== 'plugin/MovieCollection/action') throw new Error('Wrong POST path')
        posts.push(clone(body))
        const s = entries.find(x => x.id === body.cid)
        if (body.action === 'preview') return { token: 'preview-ticket',
          movies: s.movies.filter(m => body.ids.includes(m.id)), settings: {
            rules: ['客厅影院'], download: '/download', library: '/movies' } }
        if (body.action === 'subscribe') snapshot.results = [{ title: '远航 5', message: '新增' }]
        if (body.action === 'scan') scanning = true
        if (body.action === 'flag') s[body.key] = body.value
        if (body.action === 'box') return { options: { existing: '远航' }, box_id: body.bind,
          versions: { 11: { copy: '本地 4K' } }, blocked: !body.bind, create: false,
          message: '核对绑定', add: ['远航 1'], token: body.bind ? 'box-ticket' : '' }
        return { message: '已处理' }
      },
    }
    vue.createApp(view, { api, initialConfig: { enabled: true },
      onSave: data => events.push(['save', clone(data)]), onClose: () => events.push(['close']),
      onSwitch: mode => events.push(['switch', mode]) }).mount('#app')
  }, component)
  await page.waitForFunction(() => document.styleSheets.length > 1 && document.querySelector('.mc-card, .mc-config'))
  return page
}

const button = (page, name) => page.getByRole('button', { name, exact: typeof name === 'string' })
const posts = page => page.evaluate(() => window.posts)
const last = async page => (await posts(page)).at(-1)
async function fits(page) {
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'page overflow')
}

test('Page · 宽屏海报墙、搜索、筛选和普通订阅确认', async t => {
  const p = await mount(t, 'Page', 1220)
  await fits(p)
  assert.equal(await p.locator('.wall').evaluate(e => getComputedStyle(e).display), 'grid')
  assert.equal(await p.locator('.mc-card').count(), 4)
  assert.match(await p.locator('.mc-card').first().innerText(), /回望/)
  await button(p, /^已收齐/).click()
  assert.equal(await p.locator('.mc-card').count(), 1)
  await button(p, /^全部/).click()
  await p.getByRole('searchbox').fill('film 1-4')
  assert.equal(await p.locator('.mc-card').count(), 1)
  await p.locator('.mc-card').click()
  assert.match(await p.locator('.numbers').innerText(), /3 \/ 6 已收 · 缺 3 部 · 可补 1 部/)
  assert.equal(await p.locator('.mc-movie input:enabled').count(), 1)
  await p.getByLabel('全选可补影片').check()
  await button(p, /补全所选/).click()
  const modal = p.getByRole('dialog')
  await modal.waitFor()
  assert.deepEqual(await posts(p), [{ action: 'preview', cid: 1, ids: [15] }])
  assert.match(await modal.innerText(), /客厅影院/)
  assert.match(await modal.innerText(), /自动开始下载/)
  await button(modal, '取消').click()
  assert.equal((await posts(p)).length, 1)
  await button(p, /补全所选/).click()
  await button(modal, '确认新增 1 条普通订阅').click()
  await modal.waitFor({ state: 'hidden' })
  assert.deepEqual(await last(p), { action: 'subscribe', token: 'preview-ticket', ids: [15] })
  assert.match(await p.locator('.record').innerText(), /远航 5.*新增/)
  await button(p, '设置').click()
  await button(p, '关闭').click()
  assert.deepEqual(await p.evaluate(() => window.events), [['switch', 'config'], ['close']])
})

test('AppPage · 手机布局、待核对、逐系列授权和修改合集后重新预览', async t => {
  const p = await mount(t, 'AppPage', 360)
  await fits(p)
  assert.equal(await p.getByRole('link', { name: '插件设置' }).getAttribute('href'), '#/plugins?tab=installed&id=MovieCollection')
  assert.equal(await button(p, '关闭').count(), 0)
  await button(p, /^待核对/).click()
  await p.getByLabel('未识别电影 的 TMDB 电影 ID').fill('99')
  await button(p, '保存匹配').click()
  assert.deepEqual(await last(p), { action: 'fix', item: 'jf1', mid: 99 })
  await button(p, /^全部/).click()
  await button(p, /^远航/).click()
  await fits(p)
  await button(p, '追更').click()
  assert.deepEqual(await last(p), { action: 'flag', cid: 1, key: 'follow', value: true })
  await button(p, '允许自动补全').click()
  await button(p, '确认授权').click()
  assert.deepEqual(await last(p), { action: 'flag', cid: 1, key: 'automatic', value: true })
  await button(p, '预览合集').click()
  const modal = p.getByRole('dialog')
  await modal.waitFor()
  assert(await button(modal, '确认同步').isDisabled())
  await modal.getByRole('combobox').first().selectOption('existing')
  await button(modal, '重新预览').click()
  await modal.getByRole('combobox').last().selectOption('copy')
  assert.equal(await button(modal, '确认同步').count(), 0)
  await button(modal, '重新预览').click()
  assert.deepEqual(await last(p), { action: 'box', cid: 1, bind: 'existing', choices: { 11: 'copy' } })
  await button(modal, '确认同步').click()
  assert.deepEqual(await last(p), { action: 'sync', token: 'box-ticket' })
})

test('Page · 批量取消勾选和定时回读扫描状态', async t => {
  const p = await mount(t, 'Page', 780)
  await button(p, '扫描系列').click()
  assert.deepEqual(await last(p), { action: 'scan', force: false })
  await button(p, '处理中').waitFor()
  await button(p, '扫描系列').waitFor()
  await button(p, /^星港/).click()
  await p.getByLabel('全选可补影片').check()
  await button(p, /补全所选/).click()
  await p.getByRole('dialog').getByRole('checkbox').first().uncheck()
  await button(p, '确认新增 1 条普通订阅').click()
  assert.deepEqual((await posts(p)).slice(-2), [
    { action: 'preview', cid: 2, ids: [22, 23] },
    { action: 'subscribe', token: 'preview-ticket', ids: [23] },
  ])
})

test('Config · 选库校验、默认不开自动写入、数字阈值及缓存清理确认', async t => {
  const p = await mount(t, 'Config', 360)
  await p.getByLabel('本地电影').waitFor()
  await fits(p)
  await button(p, '保存配置').click()
  assert.match(await p.getByRole('status').innerText(), /请读取并勾选/)
  await p.getByLabel('本地电影').check()
  assert.equal(await p.getByLabel('允许同步 Jellyfin 合集').isChecked(), false)
  const auto = p.getByLabel('允许按系列自动补全')
  assert.equal(await auto.isChecked(), false)
  await auto.check()
  await p.getByLabel('每天最多自动订阅').fill('4')
  await button(p, '保存配置').click()
  const [[name, cfg]] = await p.evaluate(() => window.events)
  assert.equal(name, 'save')
  assert.deepEqual(cfg.libraries, ['a'])
  assert.equal(cfg.limit, 4)
  assert.equal(cfg.sync, false)
  assert.equal(cfg.auto, true)
  await button(p, '清除系列资料缓存').click()
  assert.deepEqual(await posts(p), [])
  await button(p, /^确认清除/).click()
  assert.deepEqual(await posts(p), [{ action: 'clear' }])
})
