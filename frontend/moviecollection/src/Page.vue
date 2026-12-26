<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'

type Movie = {
  id: number
  title: string
  original: string
  date: string
  poster: string
  owned: boolean
  available: boolean
  status: string
  reasons: string[]
  versions: string[]
  ignored: boolean
  held: boolean
  auto_reason: string
}
type Series = {
  id: number
  name: string
  poster: string
  owned: number
  total: number
  missing: number
  available: number
  complete: boolean
  review: boolean
  ignored: boolean
  follow: boolean
  automatic: boolean
  synced: boolean
  movies: Movie[]
}
type Issue = { item: string; title: string; reason: string }
type Snapshot = {
  enabled?: boolean
  busy?: boolean
  message?: string
  error?: string
  report?: { time?: string; total?: number; cache?: number; issues?: Issue[]; series?: Series[] }
  auto?: boolean
  sync?: boolean
  results?: { title: string; message: string }[]
}
type Preview = {
  token: string
  movies: Movie[]
  settings: { rules?: string[]; download?: string; library?: string }
}
type Options = Record<string, string>
type Box = {
  token: string
  message: string
  add: string[]
  options: Options
  versions: Record<string, Options>
  box_id: string
  blocked: boolean
  create: boolean
}
type Mode = 'subscribe' | 'box' | 'automatic' | 'resume'
const props = defineProps<{ api: any; pluginId?: string; navKey?: string }>()
const emit = defineEmits(['switch', 'close'])
const route = 'plugin/' + (props.pluginId || 'MovieCollection') + '/'
const state = shallowRef<Snapshot>({})
const operation = ref('')
const loading = ref(true)
const fault = ref('')
const notice = ref('')
const blocked = computed(() => !!operation.value || !!state.value.busy || !state.value.enabled)
const report = computed(() => state.value.report || {})
const root = ref<HTMLElement>()
const results = ref<HTMLDetailsElement>()
let timer: ReturnType<typeof setTimeout> | undefined
let generation = 0
let disposed = false

async function refresh() {
  clearTimeout(timer)
  const id = ++generation
  try {
    const data: Snapshot = await props.api.get(route + 'state')
    if (id !== generation || disposed) return
    if (typeof data?.enabled !== 'boolean') throw new Error()
    if (state.value.busy && !data.busy) notice.value = ''
    state.value = data
    if (data.busy) timer = setTimeout(refresh, 1800)
    if (currentId.value && !current.value) currentId.value = 0
  } catch {
    if (id !== generation || disposed) return
    fault.value = '暂时无法读取插件状态，请检查连接后刷新。'
  } finally {
    if (id === generation) loading.value = false
  }
}

async function action<T = unknown>(name: string, payload: object, readOnly = false) {
  if (blocked.value) return
  operation.value = name
  fault.value = notice.value = ''
  try {
    const response = await props.api.post(route + 'action', { action: name, ...payload })
    if (!response || response.error) {
      fault.value = response?.error || '插件未返回结果，请刷新状态后核对。'
      return
    }
    if (!readOnly) notice.value = response.message || ''
    return response as T
  } catch {
    fault.value = readOnly ? '预览失败，请检查连接后重试。' : '未收到操作结果。请先核对最新状态，避免重复提交。'
  } finally {
    if (!readOnly) await refresh()
    operation.value = ''
  }
}

onMounted(refresh)
onBeforeUnmount(() => {
  disposed = true
  clearTimeout(timer)
})

const currentId = ref(0)
const all = computed(() => report.value.series || [])
const current = computed(() => all.value.find(s => s.id === currentId.value))
const tab = ref('全部')
const search = ref('')
const query = computed(() => search.value.toLowerCase().trim())
const showCount = ref(48)
const issueCount = ref(20)
const fixes = ref<Options>({})
const selected = ref<number[]>([])
const issues = computed(() => (report.value.issues || []).filter(i =>
  (i.title + ' ' + i.reason + ' ' + i.item).toLowerCase().includes(query.value)))
const filters: Record<string, (s: Series) => boolean> = {
  '全部': () => true,
  '只差一部': s => s.missing === 1 && !s.review,
  '可订阅': s => s.available > 0 && !s.ignored,
  '已收齐': s => s.complete,
  '待核对': s => s.review,
  '追更': s => s.follow,
  '已忽略': s => s.ignored || s.movies.some(m => m.ignored),
}
const counts = computed(() => Object.keys(filters).map(name => ({
  name,
  count: Math.max(all.value.filter(filters[name]).length, name === '待核对' ? report.value.issues?.length || 0 : 0),
})))
const visible = computed(() => all.value.filter(s => filters[tab.value](s) && (!query.value ||
  s.name.toLowerCase().includes(query.value) ||
  s.movies.some(m => (m.title + ' ' + m.original).toLowerCase().includes(query.value))))
  .sort((a, b) => Number(a.ignored) - Number(b.ignored) || Number(b.missing === 1) - Number(a.missing === 1)
    || Number(b.available > 0) - Number(a.available > 0) || b.available - a.available))
watch([tab, search], () => { showCount.value = 48; issueCount.value = 20 })
const movies = computed(() => [...(current.value?.movies || [])]
  .sort((a, b) => (a.date || '9999').localeCompare(b.date || '9999')))
const eligible = computed(() => movies.value.filter(m => m.available && !m.ignored && !current.value?.ignored).map(m => m.id))
const picks = computed(() => eligible.value.filter(id => selected.value.includes(id)))
const allChecked = computed(() => !!eligible.value.length && picks.value.length === eligible.value.length)
function openSeries(id: number) {
  if (operation.value) return
  currentId.value = id
  selected.value = []
  notice.value = ''
  nextTick(() => {
    root.value?.focus({ preventScroll: true })
    root.value?.scrollIntoView({ block: 'start', behavior: 'instant' })
  })
}
function poster(s: Series) {
  const path = s.poster || s.movies.find(m => m.poster)?.poster || ''
  return /^https?:\/\//i.test(path) ? path : ''
}
function brokenImage(e: Event) {
  const img = e.target as HTMLImageElement
  img.hidden = true
}
function flag(key: string, value: boolean, mid?: number) {
  return action('flag', { cid: currentId.value, key, value, ...(mid ? { mid } : {}) })
}
async function fix(item: string) {
  if (!/^[1-9]\d{0,9}$/.test(fixes.value[item])) return
  if (await action('fix', { item, mid: Number(fixes.value[item]) })) delete fixes.value[item]
}

const modal = ref<HTMLDialogElement>()
const mode = ref<Mode>('subscribe')
const preview = shallowRef<Preview>()
const confirmed = ref<number[]>([])
const resume = shallowRef<Movie>()
const box = shallowRef<Box>()
const bind = ref('')
const choices = ref<Options>({})
const variants = ref<Record<string, Options>>({})
const dirty = ref(false)
async function show(which: Mode) {
  fault.value = ''
  mode.value = which
  await nextTick()
  if (!modal.value?.open) modal.value?.showModal()
}
function dismiss() {
  if (operation.value) return
  modal.value?.close()
  preview.value = box.value = undefined
  confirmed.value = []
}
async function checkSubscription() {
  const data = await action<Preview>('preview', { cid: currentId.value, ids: picks.value }, true)
  if (!data) return
  preview.value = data
  confirmed.value = data.movies.filter(m => m.available && picks.value.includes(m.id)).map(m => m.id)
  await show('subscribe')
}
async function checkBox(reset = false) {
  if (reset) {
    bind.value = ''
    choices.value = {}
    variants.value = {}
  }
  const data = await action<Box>('box', { cid: currentId.value, bind: bind.value, choices: choices.value }, true)
  if (!data) return
  box.value = data
  bind.value = data.box_id || bind.value
  variants.value = { ...variants.value, ...data.versions }
  dirty.value = false
  await show('box')
}
function switchBinding() {
  choices.value = {}
  variants.value = {}
  dirty.value = true
}
async function commit(name: 'subscribe' | 'sync' | 'automatic' | 'resume') {
  if (blocked.value) return
  if (name === 'subscribe' && (!preview.value?.token || !confirmed.value.length)) return
  if (name === 'sync' && (dirty.value || !box.value?.token || box.value.blocked || !state.value.sync)) return
  let ok
  if (name === 'subscribe') ok = await action(name, { token: preview.value?.token, ids: confirmed.value })
  if (name === 'sync') ok = await action(name, { token: box.value?.token })
  if (name === 'automatic') ok = await flag(name, true)
  if (name === 'resume') ok = await flag(name, true, resume.value?.id)
  if (!ok) {
    if (name === 'subscribe' && preview.value) preview.value = { ...preview.value, token: '' }
    if (name === 'sync') dirty.value = true
    return
  }
  dismiss()
  if (name === 'subscribe') selected.value = []
  if (results.value && ['subscribe', 'sync'].includes(name)) results.value.open = true
}
</script>

<template>
  <section ref="root" class="mc" tabindex="-1" aria-label="电影系列管家">
    <header class="toolbar">
      <div class="identity">
        <h2>电影系列管家</h2>
        <small v-if="report.time">{{ report.time }} · 扫描 {{ report.total }} 部 · 复用缓存 {{ report.cache }} 项</small>
        <small v-else>按系列发现缺片，确认后交给 MoviePilot 订阅</small>
      </div>
      <div class="actions">
        <button class="primary" :disabled="blocked" @click="action('scan', { force: false })">
          <svg width="17" height="17" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9V4h5m6 0h5v5M4 15v5h5m6 0h5v-5M3 12h18" /></svg>
          {{ state.busy ? '处理中' : '扫描系列' }}
        </button>
        <button :disabled="blocked" title="跳过系列资料缓存，重新核对库存" @click="action('scan', { force: true })">强制刷新</button>
        <a v-if="navKey" class="config" href="#/plugins?tab=installed&id=MovieCollection">插件设置</a>
        <template v-else>
          <button @click="emit('switch', 'config')">设置</button>
          <button class="icon" aria-label="关闭" @click="emit('close')">
            <svg width="18" height="18" viewBox="0 0 24 24"><path d="M5 5l14 14M19 5 5 19" /></svg>
          </button>
        </template>
      </div>
    </header>

    <div class="messages" aria-live="polite">
      <div v-if="loading || state.busy || operation" class="loader" role="progressbar" aria-label="正在处理"></div>
      <p v-if="fault || state.error" class="banner warning" role="alert">
        {{ fault || state.error }}
        <button class="text" :disabled="!!operation" @click="fault = ''; refresh()">刷新状态</button>
      </p>
      <p v-if="notice || state.message" class="banner">{{ state.busy ? state.message || '正在处理…' : notice || state.message }}</p>
      <p v-if="!loading && state.enabled === false" class="banner">请先在设置中启用插件，选择 Jellyfin 电影库。</p>
    </div>
    <details v-if="state.results?.length" ref="results" class="record">
      <summary>最近操作 · {{ state.results.length }} 项</summary>
      <p v-for="(r, i) in state.results" :key="i"><strong>{{ r.title }}</strong>　{{ r.message }}</p>
    </details>

    <template v-if="current">
      <button class="text back" @click="openSeries(0)">‹　返回系列</button>
      <div class="overview">
        <div class="art">
          <span>{{ current.name.slice(0, 2) }}</span>
          <img v-if="poster(current)" :src="poster(current)" referrerpolicy="no-referrer" alt="" @error="brokenImage">
        </div>
        <div class="identity">
          <h2>{{ current.name }}</h2>
          <p class="numbers">{{ current.total ? `${current.owned} / ${current.total} 已收` : '暂无已上映作品' }}
            · 缺 {{ current.missing }} 部 · 可补 {{ current.available }} 部</p>
          <small>TMDB 合集 {{ current.id }} · 共 {{ movies.length }} 部作品{{ current.review ? ' · 部分资料待核对' : '' }}</small>
          <div class="actions flags">
            <button :aria-pressed="current.follow" :disabled="blocked" @click="flag('follow', !current.follow)">
              {{ current.follow ? '已追更' : '追更' }}
            </button>
            <button :disabled="blocked" @click="flag('ignored', !current.ignored)">
              {{ current.ignored ? '取消忽略系列' : '忽略系列' }}
            </button>
            <button v-if="state.auto || current.automatic" :aria-pressed="current.automatic"
              :disabled="blocked || (!current.automatic && current.ignored)"
              @click="current.automatic ? flag('automatic', false) : show('automatic')">
              {{ current.automatic ? '停用自动补全' : '允许自动补全' }}
            </button>
            <button v-if="state.sync" :disabled="blocked" @click="checkBox(true)">预览合集</button>
            <button v-if="current.synced" :disabled="blocked" @click="flag('synced', false)">停止合集同步</button>
          </div>
          <small class="hint">追更仅发提醒。{{ state.auto ? '自动补全仅在定时任务中运行。' : '自动补全已全局关闭。' }}
            {{ !state.sync ? '可在设置中开启 Jellyfin 合集同步。' : '' }}</small>
        </div>
      </div>

      <div class="selection">
        <label><input type="checkbox" :checked="allChecked" :indeterminate.prop="!!picks.length && !allChecked"
          :disabled="!eligible.length || blocked" @change="selected = allChecked ? [] : [...eligible]">全选可补影片</label>
        <button class="primary" :disabled="!picks.length || blocked" @click="checkSubscription">补全所选（{{ picks.length }}）</button>
      </div>
      <div v-for="m in movies" :key="m.id" class="mc-movie">
        <input v-model="selected" type="checkbox" :value="m.id" :aria-label="'选择' + m.title"
          :disabled="!eligible.includes(m.id) || blocked">
        <div class="art mini">
          <img v-if="m.poster && /^https?:\/\//i.test(m.poster)" :src="m.poster" referrerpolicy="no-referrer"
            alt="" loading="lazy" @error="brokenImage">
        </div>
        <div class="identity">
          <div class="title"><strong>{{ m.title }}</strong><span class="tag" :class="{ good: m.owned, accent: m.available }">{{ m.status }}</span></div>
          <small>{{ m.date || '日期待定' }} · TMDB {{ m.id }} {{ m.original !== m.title ? m.original : '' }}</small>
          <small v-for="(v, i) in m.versions" :key="i">{{ v }}</small>
          <small v-if="m.reasons?.some(r => r !== m.status)">{{ m.reasons.filter(r => r !== m.status).join(' · ') }}</small>
          <small v-if="m.auto_reason" class="caution">自动补全 · {{ m.auto_reason }}</small>
        </div>
        <div class="actions">
          <button v-if="m.held" class="text" :disabled="blocked" @click="resume = m; show('resume')">恢复补全</button>
          <button v-if="!m.owned || m.ignored" class="text" :disabled="blocked" @click="flag('ignored', !m.ignored, m.id)">
            {{ m.ignored ? '取消忽略' : '忽略' }}
          </button>
        </div>
      </div>
    </template>

    <template v-else-if="report.time || all.length || issues.length">
      <div class="finder">
        <nav aria-label="筛选系列">
          <button v-for="f in counts" :key="f.name" :aria-pressed="tab === f.name" @click="tab = f.name">
            {{ f.name }} <span>{{ f.count }}</span>
          </button>
        </nav>
        <label class="search">
          <svg width="17" height="17" viewBox="0 0 24 24" aria-hidden="true"><circle cx="10" cy="10" r="7" /><path d="M16 16l5 5" /></svg>
          <input v-model="search" type="search" aria-label="搜索系列或片名" placeholder="搜索系列或片名">
        </label>
      </div>

      <section v-if="tab === '待核对' && issues.length" class="review">
        <h3>待核对条目 · {{ issues.length }}</h3>
        <small>匹配只保存在本插件内。核对电影 ID 后保存，Jellyfin 原始资料保持不变。</small>
        <div v-for="(issue, i) in issues.slice(0, issueCount)" :key="issue.item + '-' + i" class="issue">
          <div class="identity"><strong>{{ issue.title }}</strong><small>{{ issue.reason }} {{ issue.item ? ' · ' + issue.item : '' }}</small></div>
          <form v-if="issue.item" class="actions" @submit.prevent="fix(issue.item)">
            <input v-model.trim="fixes[issue.item]" required pattern="[1-9][0-9]{0,9}" inputmode="numeric"
              placeholder="TMDB 电影 ID" :aria-label="issue.title + ' 的 TMDB 电影 ID'">
            <button :disabled="blocked || !fixes[issue.item]">保存匹配</button>
          </form>
        </div>
        <button v-if="issueCount < issues.length" class="text" @click="issueCount += 20">加载更多条目</button>
      </section>

      <div class="wall">
        <button v-for="s in visible.slice(0, showCount)" :key="s.id" class="mc-card"
          :aria-label="`${s.name}，已收 ${s.owned} 部，缺 ${s.missing} 部`" @click="openSeries(s.id)">
          <div class="art">
            <span>{{ s.name.slice(0, 2) }}</span>
            <img v-if="poster(s)" :src="poster(s)" loading="lazy" referrerpolicy="no-referrer" alt="" @error="brokenImage">
            <b v-if="s.ignored || s.review || s.complete || s.available" :class="{ complete: s.complete, ready: s.available }">
              {{ s.ignored ? '已忽略' : s.review ? '待核对' : s.complete ? '已收齐' : '可补 ' + s.available + ' 部' }}
            </b>
          </div>
          <strong :title="s.name">{{ s.name }}</strong>
          <small>{{ s.total ? `${s.owned} / ${s.total} 已收 · 缺 ${s.missing} 部` : '暂无已上映作品' }}</small>
          <span class="bar"><i :style="{ width: (s.total ? Math.min(100, 100 * s.owned / s.total) : 0) + '%' }"></i></span>
        </button>
      </div>
      <button v-if="visible.length > showCount" class="more" @click="showCount += 48">加载更多系列 · 剩余 {{ visible.length - showCount }}</button>
      <p v-if="!visible.length && !(tab === '待核对' && issues.length)" class="empty">
        {{ query ? '没有找到相关系列，试试其他片名。' : '这里暂时没有符合条件的系列。' }}
      </p>
    </template>
    <div v-else-if="!loading" class="empty">
      <h3>从已收藏的电影开始</h3>
      <p>选择电影库后点击「扫描系列」，这里会按上映顺序列出已收影片和缺片。</p>
    </div>
    <footer class="credit">
      <a href="https://www.themoviedb.org/?language=zh-CN" target="_blank" rel="noopener noreferrer">TMDB</a>
      This product uses the TMDB API but is not endorsed or certified by TMDB.
    </footer>

    <dialog ref="modal" aria-labelledby="mc-heading" @cancel.prevent="dismiss">
      <form v-if="mode === 'subscribe' && preview" @submit.prevent="commit('subscribe')">
        <header><h3 id="mc-heading">确认普通订阅</h3><small>{{ current?.name }}</small></header>
        <div class="body">
          <p class="banner warning">创建后 MP 可能自动开始下载。仅提交勾选的电影，已收版本保持不变。</p>
          <dl>
            <dt>规则组</dt><dd>{{ preview.settings.rules?.join('、') || '未确认' }}</dd>
            <dt>下载目录</dt><dd>{{ preview.settings.download || '未确认' }}</dd>
            <dt>入库目录</dt><dd>{{ preview.settings.library || '未确认' }}</dd>
          </dl>
          <label v-for="m in preview.movies" :key="m.id" class="option">
            <input v-model="confirmed" type="checkbox" :value="m.id" :disabled="!m.available || !picks.includes(m.id) || blocked">
            <span><strong>{{ m.title }}</strong><small>TMDB {{ m.id }} · {{ m.reasons?.join(' · ') || m.status }}</small></span>
          </label>
          <p v-if="fault" class="banner warning" role="alert">{{ fault }}</p>
        </div>
        <footer>
          <button type="button" :disabled="!!operation" @click="dismiss">取消</button>
          <button class="primary" :disabled="blocked || !confirmed.length || !preview.token">确认新增 {{ confirmed.length }} 条普通订阅</button>
        </footer>
      </form>
      <form v-else-if="mode === 'box' && box" @submit.prevent="dirty ? checkBox() : commit('sync')">
        <header><h3 id="mc-heading">Jellyfin 合集预览</h3><small>{{ current?.name }}</small></header>
        <div class="body">
          <p class="banner" :class="{ warning: box.blocked }">{{ dirty ? '选择已更改，请重新预览。' : box.message }}</p>
          <label v-if="Object.keys(box.options || {}).length" class="field">绑定现有合集
            <select v-model="bind" :disabled="blocked" @change="switchBinding">
              <option value="">请选择已确认的合集</option>
              <option v-for="(name, id) in box.options" :key="id" :value="id">{{ name }} · {{ id }}</option>
            </select>
          </label>
          <label v-for="(opts, mid) in variants" :key="mid" class="field">{{ movies.find(m => String(m.id) === mid)?.title || mid }} · 选择版本
            <select v-model="choices[mid]" :disabled="blocked" @change="dirty = true">
              <option :value="undefined">暂不指定</option>
              <option v-for="(label, id) in opts" :key="id" :value="id">{{ label }}</option>
            </select>
          </label>
          <div v-if="!dirty && box.add?.length" class="append">
            <strong>拟追加 {{ box.add.length }} 部</strong>
            <p v-for="(name, i) in box.add" :key="i">{{ name }}</p>
          </div>
          <small>确认后将{{ box.create ? '创建' : '绑定' }}此合集，并在入库后追加新成员，不移除已有成员。</small>
          <p v-if="fault" class="banner warning" role="alert">{{ fault }}</p>
        </div>
        <footer>
          <button type="button" :disabled="!!operation" @click="dismiss">取消</button>
          <button v-if="dirty" class="primary" :disabled="blocked">重新预览</button>
          <button v-else class="primary" :disabled="blocked || box.blocked || !box.token || !state.sync">确认同步</button>
        </footer>
      </form>
      <form v-else @submit.prevent="commit(mode === 'automatic' ? 'automatic' : 'resume')">
        <header><h3 id="mc-heading">{{ mode === 'automatic' ? '允许自动补全' : '恢复补全' }}</h3></header>
        <div class="body">
          <p v-if="mode === 'automatic'">允许定时任务为《{{ current?.name }}》自动创建普通订阅。达到配置条件后，MP 可能自动开始下载。</p>
          <p v-else>请先核对《{{ resume?.title }}》的订阅和下载记录。恢复补全会关闭本系列的自动补全授权，需要时可再次开启。</p>
          <p v-if="fault" class="banner warning" role="alert">{{ fault }}</p>
        </div>
        <footer>
          <button type="button" :disabled="!!operation" @click="dismiss">取消</button>
          <button class="primary" :disabled="blocked">{{ mode === 'automatic' ? '确认授权' : '确认恢复' }}</button>
        </footer>
      </form>
    </dialog>
  </section>
</template>

<style scoped>
.mc {
  --paper: rgb(var(--v-theme-surface, 255, 255, 255));
  --ink: rgb(var(--v-theme-on-surface, 27, 35, 48));
  --muted: color-mix(in srgb, var(--ink) 68%, var(--paper));
  --line: color-mix(in srgb, var(--ink) 14%, transparent);
  --faint: color-mix(in srgb, var(--ink) 5%, transparent);
  --teal: color-mix(in srgb, var(--ink) 34%, #009885);
  --wash: color-mix(in srgb, var(--teal) 10%, var(--paper));
  --amber: color-mix(in srgb, var(--ink) 46%, #de850e);
  --radius: 10px;
  container-type: inline-size;
  padding: clamp(14px, 2.3vw, 28px);
  color: var(--ink);
  background: var(--paper);
  font: 14px/1.55 system-ui, "PingFang SC", sans-serif;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
  scroll-margin-block-start: 64px;
  outline: none;
  width: 100%;
}
@media (prefers-color-scheme: dark) {
  .mc { --paper: rgb(var(--v-theme-surface, 28, 32, 42)); --ink: rgb(var(--v-theme-on-surface, 239, 243, 249)); }
}
.mc, .mc * { box-sizing: border-box; }
.mc :is(p, h2, h3, dl, dd) { margin: 0; }
.mc h2 { font-size: 21px; letter-spacing: .015em; font-weight: 700; line-height: 1.35; }
.mc h3 { font-size: 17px; line-height: 1.5; }
.mc small { display: block; font-size: 12.5px; line-height: 1.55; color: var(--muted); margin-top: 3px; }
.mc svg { fill: none; stroke: currentColor; stroke-linecap: round; stroke-width: 1.9; flex: none; }
.mc :is(button, input, select) { font: inherit; color: inherit; }
.mc button, .mc :is(input:not([type="checkbox"]), select) {
  border: 1px solid var(--line);
  background: var(--paper);
  border-radius: 8px;
  padding: 7px 12px;
  min-height: 37px;
  font-size: 13px;
}
.mc button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  cursor: pointer;
  transition: background .16s, color .16s, border-color .16s;
  font-weight: 550;
}
.mc :is(button, input, summary, select):focus-visible { outline: 2px solid var(--teal); outline-offset: 3px; }
.mc button:disabled { opacity: .52; cursor: default; }
.mc button:enabled:hover { background: var(--faint); border-color: var(--muted); }
.mc button[aria-pressed="true"] { background: var(--wash); color: var(--teal); border-color: transparent; }
.mc button.primary { color: white; background: #08786a; border-color: #08786a; }
.mc button.primary:enabled:hover { background: #056055; border-color: #056055; }
.mc button.text { background: transparent; color: var(--teal); border-color: transparent; padding-inline: 6px; }
.mc button.icon { padding-inline: 8px; }
.mc .config { color: var(--teal); padding: 7px 6px; font-size: 13px; font-weight: 600; text-decoration: none; }
.mc input[type="checkbox"] { width: 17px; height: 17px; accent-color: #08786a; margin: 0; appearance: auto; flex: none; }
.mc :is(input[type="checkbox"]:enabled, summary) { cursor: pointer; }
.toolbar, .issue, .selection, .finder { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; }
.toolbar { padding-bottom: 18px; border-bottom: 1px solid var(--line); }
.actions, .title { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.identity { min-width: 0; flex: 1 1 180px; }
.mc .banner { margin: 12px 0; padding: 10px 14px; background: var(--wash); color: var(--teal); border-radius: var(--radius); font-size: 13px; }
.mc .warning { color: var(--amber); background: color-mix(in srgb, var(--amber) 10%, var(--paper)); }
.record { font-size: 13px; margin-block: 12px; }
.record summary { font-weight: 600; color: var(--teal); }
.record p { margin-top: 6px; }
.loader { height: 3px; background: var(--wash); overflow: hidden; }
.loader::before { display: block; content: ''; width: 35%; height: 100%; background: var(--teal); animation: progress 1.4s infinite ease-in-out; }
@keyframes progress { from { transform: translateX(-100%); } to { transform: translateX(290%); } }
.finder { margin: 20px 0 18px; }
.finder nav { display: flex; flex-wrap: wrap; gap: 4px; }
.finder nav button { border-color: transparent; padding-inline: 9px; }
.finder nav span { font-size: 12px; color: var(--muted); }
.search { position: relative; flex: 1 1 180px; max-width: 300px; }
.search svg { position: absolute; top: 10px; left: 10px; color: var(--muted); }
.mc .search input { width: 100%; padding-inline-start: 34px; }
.wall { display: grid; grid-template-columns: repeat(auto-fill, minmax(148px, 1fr)); gap: 24px 16px; }
.mc button.mc-card {
  display: block;
  padding: 0;
  min-width: 0;
  text-align: left;
  border: 0;
  background: transparent;
}
.mc button.mc-card:enabled:hover { color: var(--teal); background: transparent; }
.art {
  width: 100%;
  aspect-ratio: 2 / 3;
  position: relative;
  display: grid;
  place-items: center;
  overflow: hidden;
  border-radius: var(--radius);
  isolation: isolate;
  background: linear-gradient(145deg, #355260, #132635);
}
.art > span { color: #e7f7f4; opacity: .85; font-size: 26px; letter-spacing: .07em; }
.art img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; transition: transform .25s; }
.mc-card:hover img { transform: scale(1.035); }
.art b { position: absolute; bottom: 9px; left: 9px; border-radius: 5px; padding: 3px 8px; font-size: 12px; color: #fff; background: #1c2538e8; }
.art b.complete { background: #086759ef; }
.art b.ready { color: #2a210e; background: #ffe4a4f7; }
.mc-card strong { display: block; margin-top: 9px; font-size: 14.5px; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.mc-card small { font-weight: normal; }
.bar { display: block; height: 4px; margin-top: 8px; border-radius: 4px; overflow: hidden; background: var(--line); }
.bar i { display: block; height: 100%; background: var(--teal); border-radius: inherit; }
.mc .more { display: flex; margin: 24px auto 0; }
.mc .empty { padding: 46px 12px; color: var(--muted); text-align: center; }
.empty h3 { margin-bottom: 7px; color: var(--ink); }
.review { margin-bottom: 22px; }
.issue { border-bottom: 1px solid var(--line); padding: 13px 0; }
.issue input { max-width: 140px; }
.mc .back { margin-block: 10px; padding-inline-start: 0; }
.overview { display: flex; align-items: flex-start; gap: 20px; margin-bottom: 20px; }
.overview .art { width: clamp(92px, 16%, 128px); flex: none; }
.overview .numbers { margin-top: 8px; font-weight: 600; color: var(--teal); }
.flags { margin-top: 15px; }
.mc .hint { margin-top: 8px; }
.selection { padding: 10px 14px; background: var(--faint); border-radius: var(--radius); }
.selection label, .option { display: flex; align-items: center; gap: 10px; font-size: 13px; }
.mc-movie { display: flex; align-items: center; gap: 14px; padding: 14px; border-bottom: 1px solid var(--line); }
.mini { width: 43px; flex: none; border-radius: 5px; background: var(--line); }
.tag { font-size: 12px; background: var(--faint); border-radius: 5px; padding: 2px 7px; color: var(--muted); }
.tag.good { background: var(--wash); color: var(--teal); }
.tag.accent { color: var(--amber); background: color-mix(in srgb, var(--amber) 10%, transparent); }
.mc .caution { color: var(--amber); }
.credit { margin-top: 28px; font-size: 11px; line-height: 1.6; color: var(--muted); }
.credit a { color: var(--teal); font-weight: 800; letter-spacing: .12em; margin-inline-end: 6px; text-decoration: none; }
.mc dialog {
  margin: auto;
  width: min(520px, calc(100vw - 28px));
  max-height: 88dvh;
  padding: 0;
  border: 0;
  border-radius: 16px;
  color: var(--ink);
  background: var(--paper);
  box-shadow: 0 18px 82px #0004;
}
.mc dialog::backdrop { background: #0b132469; }
.mc dialog form { display: flex; flex-direction: column; max-height: 88dvh; }
.mc dialog header, .mc dialog footer { padding: 17px 20px; }
.mc dialog header { border-bottom: 1px solid var(--line); }
.mc dialog footer { display: flex; align-items: center; justify-content: flex-end; flex-wrap: wrap; gap: 8px; border-top: 1px solid var(--line); }
.mc dialog .body { padding: 16px 20px; overflow-y: auto; overscroll-behavior: contain; }
.mc dialog .banner:first-child { margin-top: 0; }
.mc dl { display: grid; grid-template-columns: 66px 1fr; gap: 6px; margin-bottom: 16px; font-size: 13px; }
.mc dt { color: var(--muted); }
.option { border-top: 1px solid var(--line); padding: 11px 0; }
.field { display: grid; gap: 6px; margin-bottom: 14px; font-size: 13px; }
.mc select { width: 100%; min-width: 0; appearance: auto; cursor: pointer; }
.append { margin-bottom: 12px; }
.append p { margin-top: 6px; }
@container (max-width: 620px) {
  .mc .toolbar { align-items: flex-start; }
  .toolbar .identity { flex-basis: 100%; }
  .toolbar .actions { width: 100%; }
  .toolbar .icon { margin-left: auto; }
  .search { flex-basis: 100%; max-width: none; order: -1; }
  .finder nav { gap: 2px; }
  .finder nav button { padding: 5px 8px; }
  .wall { grid-template-columns: repeat(auto-fill, minmax(min(44%, 138px), 1fr)); gap: 18px 12px; }
  .overview { gap: 12px; }
  .overview .art { width: 80px; }
  .overview h2 { font-size: 18px; }
  .flags { gap: 5px; }
  .flags button, .selection button { padding-inline: 8px; }
  .selection { gap: 6px; padding: 8px; }
  .mc-movie { padding: 12px 8px; gap: 9px; display: grid; grid-template-columns: 17px 40px 1fr; }
  .mc-movie .mini { width: 40px; }
  .mc-movie .actions { grid-column: 3; }
  .mc-movie .actions:empty { display: none; }
  .mc-movie .actions button { min-height: 32px; padding: 3px 0; }
}
@media (prefers-reduced-motion: reduce) {
  .mc * { transition: none; }
  .loader::before { animation: none; width: 100%; }
}
</style>
