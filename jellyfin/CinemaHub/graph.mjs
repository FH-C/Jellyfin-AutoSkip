import assert from 'node:assert/strict'

// Only primary events are accepted. All guards and delayed transitions live on the hub.
export function plan(config) {
    const {id, devices, bridge, lights, curtains = [], globals:g, owner, movieMode} = config
    assert(typeof id === 'string' && /^[0-9]{13}$/.test(id), '使用新规则的 13 位时间戳 ID')
    const globalIds = ['enabled','away','mode','owner'].map(key => g[key])
    assert(globalIds.every(name => /^[A-Za-z0-9]+$/.test(name || '')) && new Set(globalIds).size === 4)
    assert(Number.isSafeInteger(owner) && owner > 0 && Number.isSafeInteger(movieMode) && movieMode > 0)
    const scope = 'R'+id
    const variables = {phase:0, request:0, deadline:0, remaining:0, prevMode:0, prevOwner:0, closed:0}
    const cards = [], edges = []
    const seen = new Set()
    const wire = (source, to, input) => {
        const [from,pin='output'] = source.split(':')
        edges.push({from,pin,to,input})
    }
    function add(source, type, params = {}, input = 'input') {
        const key = 'c'+(cards.length+1)
        cards.push({id:key, type, ...params})
        if (source) wire(source,key,input)
        return key
    }
    function merge(...inputs) {
        const key = add(null,'signalOr',{inputs:inputs.length})
        inputs.forEach((src,i) => wire(src,key,'input'+i))
        return key
    }
    function dev(d) {
        assert(devices[d.device]?.did && Number.isInteger(d.siid))
        return {deviceDid:devices[d.device].did, deviceSiid:d.siid}
    }
    function event(name) {
        return add(null,'deviceInput',{...dev(bridge), deviceEvent:'virtual-event',
            deviceEventArgs:[bridge.piid+'=cinema.'+name]})
    }
    function variable(name) {
        const local = Object.hasOwn(variables,name)
        assert(local || Object.hasOwn(g,name))
        return {varScope:local ? scope : 'global', varId:local ? name : g[name]}
    }
    function ref(name) {
        const v = variable(name)
        return '$'+v.varScope+'.'+v.varId
    }
    const set = (src,name,expr) => add(src,'varSetNumber',{...variable(name),expr:String(expr)})
    const check = (src,name,op,threshold,threshold2) =>
        add(src,src?'varGet':'varChange',{...variable(name),varType:'number',op,threshold,
            ...(threshold2 == null? {} : {threshold2})})
    const eq = (src,name,n) => check(src,name,'eq',n)
    const active = src => check(src,'phase','between',1,4)
    const valid = src => eq(eq(src,'enabled',1),'away',0)
    const ours = src => eq(eq(valid(src),'owner',owner),'mode',movieMode)
    const still = (src,phase) => eq(ours(src),'phase',phase)
    const write = (src,d,deviceProperty,value) =>
        add(src,'deviceOutput',{...dev(d),deviceProperty,value:String(value)},'trigger')
    const wait = src => add(src,'delay',{duration:'1s'})
    const renew = src => set(src,'deadline','now()+180000')
    assert(lights.length && lights.some(l => l.levels), '至少指定一条有亮度参数的观影灯')
    for (const d of [...lights,...curtains]) {
        const target = dev(d).deviceDid + ':' + d.siid
        assert(!seen.has(target), '灯具或窗帘通道重复')
        seen.add(target)
    }
    for (const l of lights) if (l.levels) {
        const service = devices[l.device].spec.services.find(s=>s.iid===l.siid)
        const brightness = service.properties.find(p=>p.type.split(':')[3]==='brightness')
        assert.deepEqual(brightness?.['value-range'], [1,100,1], '仅支持 1–100 步进 1 的灯具')
        const {play, pause, credits, kids} = l.levels
        assert([play,pause,credits,kids].every(v=>Number.isInteger(v) && v>=1 && v<=100))
        assert(play <= pause && pause <= credits, '播放、暂停、片尾亮度应递增')
    }
    for (const d of curtains) {
        const service = devices[d.device].spec.services.find(s=>s.iid===d.siid)
        const motor = service.properties.find(p=>p.type.split(':')[3]==='motor-control')
        const choices = motor?.['value-list']?.filter(v=>v.description.toLowerCase()==='close')
        assert(choices?.length===1 && choices[0].value===d.close, '未能确认窗帘关闭枚举')
    }
    // Phases 0 idle, 1 film, 2 kids, 3 paused, 4 credits, 5 restoring,
    // 6 manual takeover, 7 capturing. Only start and kids may acquire from idle.
    const begin = valid(merge(set(event('start'),'request',1),set(event('kids'),'request',2)))
    const idle = eq(begin,'phase',0)
    let capture = check(idle,'mode','ne',movieMode)
    capture = set(renew(capture),'phase',7)
    capture = set(set(set(capture,'closed',0),'prevMode',ref('mode')),'prevOwner',ref('owner'))
    function save(src,light,prop,name) {
        variables[name] = -1
        const read = add(set(src,name,-1),'deviceGetSetVar',{...dev(light),deviceProperty:prop,...variable(name)})
        return check(read,name,'between',prop==='on'?0:1,prop==='on'?1:100)
    }
    lights.forEach((light,i)=>{
        capture = save(capture,light,'on','power'+i)
        if (light.levels) capture = save(capture,light,'brightness','level'+i)
    })
    const claim = set(eq(valid(capture),'phase',7),'owner',owner)
    const entered = set(eq(claim,'owner',owner),'mode',movieMode)
    const again = active(idle+':output2')
    const mode = eq(merge(entered,again),'request',1)
    const movie = merge(mode, active(event('resume')))
    const kids = eq(mode+':output2','request',2)
    const next = (signal,n) => set(check(ours(signal),'phase','ne',n),'phase',n)
    const film = next(movie,1)
    const family = next(kids,2)
    const pause = next(active(event('pause')),3)
    const credits = next(active(event('credits')),4)
    if (curtains.length) {
        const close = set(eq(film,'closed',0),'closed',1)
        for (const curtain of curtains) write(close,curtain,'motor-control',curtain.close)
    }
    for (const l of lights) {
        if (!l.levels) {
            // Never dim a switch or make children watch in darkness.
            write(merge(film,family),l,'on',false)
            continue
        }
        const {play, kids:kidsLevel, pause:paused, credits:end} = l.levels
        function illuminate(source,phase,level) {
            return write(still(write(source,l,'on',true),phase),l,'brightness',level)
        }
        const mid = Math.round((play+paused)/2)
        const soften = illuminate(film,1,mid)
        write(still(wait(soften),1),l,'brightness',play)
        illuminate(family,2,kidsLevel)
        illuminate(pause,3,paused)
        const rise = illuminate(credits,4,mid)
        const brighter = write(still(wait(rise),4),l,'brightness',paused)
        write(still(wait(brighter),4),l,'brightness',end)
    }
    const stop = event('stop')
    const restore = set(ours(active(stop)),'phase',5)
    let restored = restore
    for (const [i, light] of lights.entries()) {
        const wasOn = eq(still(restored,5),'power'+i,1)
        let on = write(wasOn,light,'on',true)
        if (light.levels) on = write(still(on,5),light,'brightness',ref('level'+i))
        const off = write(eq(wasOn+':output2','power'+i,0),light,'on',false)
        restored = merge(on,off)
    }
    restored = set(still(restored,5),'mode',ref('prevMode'))
    restored = set(eq(restored,'owner',owner),'owner',ref('prevOwner'))
    set(restored,'phase',0)

    // No user operation can be reversed by stop. Never use HA presence as a guard.
    // Recheck every varChange to ignore stale notifications. The normal phase-5
    // restoration changes mode and owner itself, so those echoes must not cancel it.
    const changed = (key,expected) => check(check(null,key,'ne',expected),key,'ne',expected)
    const forced = merge(event('release'),changed('enabled',1),changed('away',0))
    const manual = merge(forced,changed('owner',owner),changed('mode',movieMode))
    const lost = set(merge(active(manual),eq(manual,'phase',7),eq(forced,'phase',5)),'phase',6)
    const abort = set(eq(stop,'phase',7),'phase',0)
    const released = set(eq(stop,'phase',6),'phase',0)
    // A failed capture or restore must age out even if the player keeps sending heartbeats.
    const beat = event('heartbeat')
    renew(merge(active(beat),eq(beat,'phase',6)))
    const tick = add(add(null,'onLoad'),'loop',{interval:'15s'},'start')
    const remaining = set(check(tick,'phase','gt',0),'remaining',ref('deadline')+'-now()')
    const expired = set(check(remaining,'remaining','lte',0),'phase',0)
    const cleanup = eq(merge(lost,expired,abort,released),'owner',owner)
    const owned = eq(cleanup,'mode',movieMode)
    const clear = set(owned,'mode',0)
    set(eq(merge(clear,owned+':output2'),'owner',owner),'owner',0)
    return {id,cards,edges,variables,globalIds,devices}
}
