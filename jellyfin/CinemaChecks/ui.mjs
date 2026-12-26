// Run with node --test jellyfin/CinemaChecks/ui.mjs after npm ci in frontend/moviecollection.
import { test, before, after } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { chromium } from '../../frontend/moviecollection/node_modules/playwright-core/index.mjs'

const html = await readFile(new URL('../CinemaLink/config.html', import.meta.url), 'utf8')
const pluginId = '7207b691-c753-46ac-9865-750ed0f43a25'
let browser
before(async () => {
  browser = await chromium.launch(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: 'chrome' })
})
after(() => browser?.close())

async function mount(t, { config = {}, admin = true, width = 1120, camel = false } = {}) {
  const page = await browser.newPage({ viewport: { width, height: 920 } })
  const errors = []
  page.setDefaultTimeout(3000)
  page.on('pageerror', err => errors.push(err.message))
  // These are DOM tests. Even a request to the local network would be unexpected.
  await page.route('**/*', route => {
    errors.push('Unexpected network request')
    return route.abort()
  })
  t.after(async () => {
    await page.close()
    assert.deepEqual(errors, [])
  })
  await page.evaluate(({ pluginId, config, admin, camel }) => {
    window.mock = { config, admin, reads: 0, refreshes: 0, saves: [], receipts: 0 }
    const m = window.mock
    window.ApiClient = {
      async getCurrentUser() { return { Policy: { IsAdministrator: m.admin } } },
      async getPluginConfiguration(id) {
        if (id !== pluginId) throw new Error('Wrong plugin')
        m.reads++
        return structuredClone(m.config)
      },
      async updatePluginConfiguration(id, body) {
        if (id !== pluginId) throw new Error('Wrong plugin')
        if (m.failSave) throw new Error('not-to-be-surfaced')
        m.saves.push(structuredClone(body))
        m.config = structuredClone(body)
        return { status: 204 }
      },
      getUrl(path) { return '/subfolder/' + path },
      async getJSON(path) {
        if (path !== '/subfolder/CinemaLink/Status') throw new Error('Wrong status path')
        m.refreshes++
        if (m.failStatus) throw new Error('not-to-be-surfaced')
        const status = {
          Mode: '仅预览', LastError: m.lastError || '',
          History: ['播放电影 · 关帘', '暂停 · 20%', '<img src=x onerror=alert(1)>'],
          Devices: [{ Id: 'living-tv', Name: '客厅电视' }, { Id: 'second-tv', Name: '客厅电视' }],
          Libraries: [{ Id: 'kids-id', Name: '儿童库' }, { Id: 'cartoon-id', Name: '动画电影' }],
        }
        return camel
          ? JSON.parse(JSON.stringify(status).replace(/"([A-Z])([a-zA-Z]*)":/g, (_, a, b) => '"' + a.toLowerCase() + b + '":'))
          : status
      },
    }
    window.Dashboard = { processPluginConfigurationUpdateResult(result) {
      if (result.status !== 204) throw new Error('Wrong update result')
      m.receipts++
    } }
  }, { pluginId, config, admin, camel })
  await page.setContent(html)
  await page.locator('#CinemaLinkPage').dispatchEvent('pageshow')
  await page.waitForFunction(() => !document.querySelector('#clRefresh').disabled || !document.querySelector('#clLoadError').hidden)
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'horizontal overflow')
  return page
}

const mock = p => p.evaluate(() => window.mock)
const save = p => p.getByRole('button', { name: '保存设置' }).click()

test('默认停用和预览，精确选设备，显式勾选儿童库并保留未知配置字段', async t => {
  const p = await mount(t, { config: { OtherField: 77 } })
  assert.equal(await p.locator('#clEnabled').isChecked(), false)
  assert.equal(await p.locator('#clPreview').isChecked(), true)
  assert.equal(await p.locator('#clLibraries input:checked').count(), 0)
  assert.equal(await p.locator('#clDevices option').count(), 3)
  assert.equal(await p.locator('#clHistory li').count(), 3)
  assert.equal(await p.locator('#clHistory img').count(), 0)
  assert.equal(await p.locator('button').filter({ hasText: /测试|触发/ }).count(), 0)
  await p.locator('#clEnabled').check()
  await save(p)
  assert.equal((await mock(p)).saves.length, 0)
  await p.locator('#clDevices').selectOption('living-tv')
  assert.equal(await p.locator('#clDeviceId').inputValue(), 'living-tv')
  await p.getByLabel('儿童库', { exact: true }).check()
  await p.locator('#clUser').fill('  家人  ')
  await save(p)
  const state = await mock(p)
  assert.deepEqual(state.saves, [{
    OtherField: 77, Enabled: true, Preview: true, User: '家人', DeviceId: 'living-tv', BridgeDeviceId: '',
    KidsLibraries: 'kids-id', WebhookUrl: '', PausePercent: 20, KidsPercent: 35, StopDelaySeconds: 5,
  }])
  assert.equal(state.receipts, 1)
  assert.equal(state.refreshes, 2)
})

test('窄屏兼容 camelCase，已有地址不回显，手工填写 ID 和库名，刷新保留草稿', async t => {
  const p = await mount(t, { width: 360, camel: true, config: {
    enabled: true, preview: false, deviceId: 'second-tv', user: '', kidsLibraries: '儿童库',
    webhookUrl: 'https://receiver.invalid/path-not-for-display', pausePercent: 18, kidsPercent: 28, stopDelaySeconds: 0,
  } })
  assert.equal(await p.locator('#clDevices').inputValue(), 'second-tv')
  assert(await p.getByLabel('儿童库', { exact: true }).isChecked())
  assert.equal(await p.locator('#clWebhookUrl').getAttribute('type'), 'password')
  assert.equal(await p.locator('#clWebhookUrl').inputValue(), '')
  assert.match(await p.locator('#clStopValue').innerText(), /立即/)
  await p.locator('#clDeviceId').fill('offline-tv')
  await p.locator('#clKidsLibraries').fill('儿童库，外语儿童, 儿童库')
  await p.locator('#clPausePercent').fill('40')
  assert.equal(await p.locator('#clPauseValue').innerText(), '40%')
  await p.evaluate(() => { window.mock.lastError = '投递失败 https://receiver.invalid/path-not-for-display' })
  await p.locator('#clRefresh').click()
  assert.doesNotMatch(await p.content(), /path-not-for-display/)
  assert.equal(await p.locator('#clDeviceId').inputValue(), 'offline-tv')
  await save(p)
  const state = await mock(p)
  assert.equal(state.saves[0].webhookUrl, 'https://receiver.invalid/path-not-for-display')
  assert.equal(state.saves[0].kidsLibraries, '儿童库,外语儿童')
  assert.equal(state.saves[0].deviceId, 'offline-tv')
  assert.equal(state.saves[0].bridgeDeviceId, '')
  assert(!('BridgeDeviceId' in state.saves[0]))
  assert.equal(state.saves[0].pausePercent, 40)
  assert.equal(state.saves[0].stopDelaySeconds, 0)
  assert(!('WebhookUrl' in state.saves[0]))
  await p.locator('#clRemove').check()
  await save(p)
  assert.equal((await mock(p)).saves.length, 1)
  await p.locator('#clPreview').check()
  await save(p)
  assert.equal((await mock(p)).saves[1].webhookUrl, '')
})

test('正式联动须有有效 HTTP(S) 接收地址，验证设备和数值边界', async t => {
  const p = await mount(t)
  await p.locator('#clEnabled').check()
  await p.locator('#clPreview').uncheck()
  await p.locator('#clDeviceId').fill('tv')
  for (const invalid of ['', 'file:///tmp/invalid', 'ftp://invalid', 'not-a-url']) {
    await p.locator('#clWebhookUrl').fill(invalid)
    await save(p)
  }
  await p.locator('#clWebhookUrl').fill('http://receiver.invalid/notify')
  for (const [id, invalid, valid] of [
    ['DeviceId', '*', 'exact-tv'], ['KidsPercent', '101', '100'], ['PausePercent', '0', '1'],
    ['StopDelaySeconds', '61', '60'], ['PausePercent', '1.5', '1'],
  ]) {
    await p.locator('#cl' + id).fill(invalid)
    await save(p)
    await p.locator('#cl' + id).fill(valid)
  }
  assert.deepEqual((await mock(p)).saves, [])
  await save(p)
  assert.deepEqual((await mock(p)).saves, [{
    Enabled: true, Preview: false, DeviceId: 'exact-tv', BridgeDeviceId: '', User: '', KidsLibraries: '',
    WebhookUrl: 'http://receiver.invalid/notify', PausePercent: 1, KidsPercent: 100, StopDelaySeconds: 60,
  }])
})

test('续播桥须使用独立精确 ID，保留大小写，清空后关闭', async t => {
  const p = await mount(t, { width: 360, config: { enabled: true, deviceId: 'living-tv', bridgeDeviceId: 'Bridge-A' } })
  const bridge = p.locator('#clBridgeDeviceId')
  assert.equal(await bridge.inputValue(), 'Bridge-A')
  assert.match(await p.locator('body').innerText(), /优先按儿童库判断/)
  assert.match(await p.locator('body').innerText(), /需重新生成并应用规则/)
  for (const invalid of ['*', 'bridge-*', '  living-tv  ']) {
    await bridge.fill(invalid)
    await save(p)
    assert.equal(await bridge.evaluate(el => el.validity.customError), true)
  }
  assert.deepEqual((await mock(p)).saves, [])
  await p.locator('#clDevices').selectOption('second-tv')
  await bridge.fill('  Exact-Bridge  ')
  await save(p)
  const saved = (await mock(p)).saves[0]
  assert.equal(saved.bridgeDeviceId, 'Exact-Bridge')
  assert.equal(saved.deviceId, 'second-tv')
  await bridge.fill('   ')
  await save(p)
  assert.equal((await mock(p)).saves[1].bridgeDeviceId, '')
})

test('非管理员不读配置，读取和保存失败可恢复，离开时清空历史与地址', async t => {
  const p = await mount(t, { admin: false })
  assert.equal((await mock(p)).reads, 0)
  assert.equal((await mock(p)).refreshes, 0)
  assert(await p.locator('#clSave').isDisabled())
  await p.evaluate(() => { window.mock.admin = true; window.mock.failStatus = true })
  await p.locator('#clRetry').click()
  assert.match(await p.locator('#clFailure').innerText(), /读取近况失败/)
  await p.evaluate(() => { window.mock.failStatus = false; window.mock.failSave = true })
  await p.locator('#clRefresh').click()
  await p.locator('#clDevices').selectOption('second-tv')
  await p.locator('#clWebhookUrl').fill('https://receiver.invalid/notify')
  await save(p)
  assert.match(await p.locator('#clFeedback').innerText(), /未确认保存结果/)
  assert.doesNotMatch(await p.locator('body').innerText(), /not-to-be-surfaced/)
  assert.equal((await mock(p)).receipts, 0)
  await p.locator('#CinemaLinkPage').dispatchEvent('pagehide')
  assert.equal(await p.locator('#clWebhookUrl').inputValue(), '')
  assert.equal(await p.locator('#clHistory li').count(), 0)
})
