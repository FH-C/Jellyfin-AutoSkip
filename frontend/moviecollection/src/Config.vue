<script setup lang="ts">
import { ref, onMounted } from 'vue'

const props = defineProps<{api:any; initialConfig?:Record<string, any>; pluginId?:string}>()
const emit = defineEmits(['save','close','switch'])
const path='plugin/'+(props.pluginId || 'MovieCollection')+'/'
const cfg=ref({
  server:'', libraries:[] as string[], enabled:false, roots:'',mapping:'',
  auto:false,sync:false,min_owned:2,percent:30,limit:3,free:500,cache_days:7,
  cron:'30 4 * * *', ...props.initialConfig,
})
const options=ref<Record<string,string>>({})
const message=ref('')
const loading=ref(false)
const clear=ref(false)
async function libraries(){
  loading.value=true
  try {
    const result=await props.api.get(path+'libraries',{params:{server:cfg.value.server.trim()}})
    options.value=result.libraries||{}
    message.value=result.error||''
  } catch {
    message.value='无法读取电影库，请检查 MP 的 Jellyfin 连接和管理员权限'
  } finally { loading.value=false }
}
function save(){
  const c=cfg.value
  if(c.enabled && (!c.libraries.length || c.libraries.some((id:string)=>!options.value[id]))){
    message.value='请读取并勾选需要盘点的电影库'
    return
  }
  if(c.cron.trim() && c.cron.trim().split(/\s+/).length!==5) {
    message.value='定时表达式需要 5 个字段'
    return
  }
  emit('save',{...c,cron:c.cron.trim(),server:c.server.trim()})
}
async function clearCache(){
  if (!clear.value) {clear.value=true;return}
  try{
    const r=await props.api.post(path+'action',{action:'clear'})
    message.value=r.error||r.message
  } catch { message.value='清除失败，请重试' }
  clear.value=false
}
onMounted(libraries)
</script>

<template>
  <form class="mc-config" @submit.prevent="save">
    <header><strong>电影系列管家</strong><label><input v-model="cfg.enabled" type="checkbox">启用插件</label></header>
    <section>
      <h3>盘点范围</h3>
      <div class="line">
        <input aria-label="Jellyfin 名称" v-model="cfg.server" placeholder="MP 中的 Jellyfin 名称，只有一台可留空" @input="cfg.libraries=[];options={}">
        <button type="button" :disabled="loading" @click="libraries">{{ loading ? '读取中…':'读取电影库' }}</button>
      </div>
      <div class="line wrap">
        <label v-for="(name,id) in options" :key="id"><input type="checkbox" v-model="cfg.libraries" :value="id">{{name}}</label>
      </div>
      <p>保存后在详情页选择「扫描系列」。同一电影跨库只计一次，STRM 仅读取索引。</p>
      <details>
        <summary>本地 NFO 与路径映射（可选）</summary>
        <label>MP 电影根目录，每行一个绝对路径<textarea v-model="cfg.roots" placeholder="/media/movies"></textarea></label>
        <label>Jellyfin 前缀 → MP 前缀，每行一对<textarea v-model="cfg.mapping" placeholder="/movies => /media/movies"></textarea></label>
      </details>
    </section>
    <section>
      <h3>刷新和提醒</h3>
      <div class="grid">
        <label>定时盘点 Cron，留空关闭<input v-model="cfg.cron"></label>
        <label>系列资料缓存天数<input type="number" min="1" max="365" required v-model.number="cfg.cache_days"></label>
      </div>
      <p>启用追更的系列每天刷新资料。整理完成后延迟 60 秒复查，合并重复事件。</p>
      <button v-if="initialConfig?.enabled" type="button" @click="clearCache">{{ clear?'确认清除，不影响匹配和操作记录':'清除系列资料缓存' }}</button>
    </section>
    <section>
      <h3>独立授权</h3>
      <label><input type="checkbox" v-model="cfg.auto">允许按系列自动补全</label>
      <p>还需在系列详情逐一授权。定时运行会创建普通订阅，可能触发下载。仅考虑已发行数字版或实体版的缺片。</p>
      <div v-if="cfg.auto" class="grid">
        <label>至少已收（部）<input type="number" required min="1" max="999" v-model.number="cfg.min_owned"></label>
        <label>至少已收（%）<input type="number" required min="1" max="100" v-model.number="cfg.percent"></label>
        <label>每天最多自动订阅（部）<input type="number" required min="1" max="999" v-model.number="cfg.limit"></label>
        <label>每个目标卷至少可用（GB）<input type="number" required min="1" max="1000000" v-model.number="cfg.free"></label>
      </div>
      <label><input type="checkbox" v-model="cfg.sync">允许同步 Jellyfin 合集</label>
      <p>在系列详情预览并确认后，才会创建或绑定合集。后续只追加新成员，关闭保留已有合集。</p>
    </section>
    <footer>
      <span role="status">{{message}}</span>
      <button type="button" @click="emit('close')">取消</button>
      <button class="save" :disabled="loading && cfg.enabled">保存配置</button>
    </footer>
  </form>
</template>

<style scoped>
.mc-config { max-width: 780px; margin:auto; padding:clamp(14px,3vw,28px); font-size:14px; color:inherit; --ink:rgb(var(--v-theme-primary,97,81,212)); --border:color-mix(in srgb,currentColor 16%,transparent); line-height:1.55 }
.mc-config :is(header,footer,.line) {display:flex;align-items:center;gap:12px}
.mc-config header {justify-content:space-between}
.mc-config strong {font-size:20px}
.mc-config section {padding:18px 0;border-bottom:1px solid var(--border)}
.mc-config h3 {font-size:16px;margin:0 0 12px}
.mc-config p {font-size:13px;opacity:.76;margin:10px 0}
.mc-config label:has([type=checkbox]) {display:flex;align-items:center;gap:8px;cursor:pointer}
.mc-config input[type=checkbox] {appearance:auto;accent-color:var(--ink);width:17px;height:17px}
.mc-config :is(input:not([type=checkbox]),textarea,button) {box-sizing:border-box;appearance:auto;border:1px solid var(--border);border-radius:9px;padding:9px 12px;background:transparent;color:inherit;min-width:0}
.mc-config :is(input:not([type=checkbox]),textarea) {display:block;width:100%}
.mc-config .grid input,.mc-config textarea {margin-top:6px}
.mc-config button,.mc-config summary {cursor:pointer;white-space:nowrap}
.mc-config button:disabled {opacity:.5}
.mc-config .grid {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(208px,100%),1fr));gap:12px;margin-bottom:18px}
.mc-config .wrap {flex-wrap:wrap;margin-top:14px}
.mc-config details label {display:block;margin-top:12px}
.mc-config footer {padding-top:16px;flex-wrap:wrap;justify-content:flex-end}
.mc-config footer span {margin-right:auto}
.mc-config .save {background:var(--ink);color:white;border:0}
</style>
