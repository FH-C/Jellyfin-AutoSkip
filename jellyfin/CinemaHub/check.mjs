// Behavioural tests follow the actual compiled pins, not a second implementation of the scene.
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {compile} from './compiler.mjs'
import {plan} from './graph.mjs'

const property = (iid, name, format, extra={}) => ({
    iid, type:'urn:miot-spec-v2:property:'+name+':1', description:name,
    format, access:['read','write','notify'], ...extra,
})
const device = (name, properties, events=[]) => ({
    did:'demo'+name, pushAvailable:true,
    spec:{type:'urn:miot-spec-v2:device:'+name+':1', description:name,
        services:[{iid:2, type:'urn:miot-spec-v2:service:'+name+':1', description:name, properties, events}]},
})

function fixture() {
    const switchOn = property(1,'on','bool')
    const dim = property(2,'brightness','uint8',{'value-range':[1,100,1]})
    return {
        id:'1700000000000', owner:999, movieMode:3,
        globals:{mode:'roomMode',owner:'roomOwner',away:'away',enabled:'enabled'},
        devices:{
            bridge:device('bridge',[property(1,'event-name','string',{access:[]})],
                [{iid:1,type:'urn:miot-spec-v2:event:virtual-event:1',description:'event',arguments:[1]}]),
            ambient:device('ambient',[switchOn,dim]),
            strip:device('strip',[switchOn,dim]),
            spot:device('spot',[switchOn]),
            blind:device('blind',[property(1,'motor-control','uint8',{access:['write'],
                'value-list':[{value:0,description:'Open'},{value:1,description:'Close'}]})]),
        },
        bridge:{device:'bridge',siid:2,piid:1},
        lights:[{device:'ambient',siid:2,levels:{play:5,pause:20,kids:35,credits:30}},
            {device:'strip',siid:2,levels:{play:3,pause:20,kids:35,credits:30}},
            {device:'spot',siid:2}],
        curtains:[{device:'blind',siid:2,close:1}],
    }
}
if (process.argv[2]==='--example') {
    console.log(JSON.stringify(fixture(),null,2))
    process.exit(0)
}
const config = process.argv[2] ? JSON.parse(readFileSync(process.argv[2],'utf8')) : fixture()
const built = await compile(plan(config))
const nodes = built.graph.nodes
const g = config.globals
const lights = config.lights.filter(l=>l.levels)
const root = config.devices
function key(lamp, property) {
    const device=root[lamp.device]
    const service=device.spec.services.find(s=>s.iid===lamp.siid)
    const prop=service.properties.find(p=>p.type.split(':')[3]===property)
    return device.did+':'+lamp.siid+':'+prop.iid
}
const onKey = lamp => key(lamp,'on')
const levelKey = lamp => key(lamp,'brightness')
function state() {
    const values = Object.fromEntries(Object.entries(built.variables).map(([key,v])=>[key,v.value]))
    Object.assign(values,{[g.enabled]:1,[g.away]:0,[g.mode]:2,[g.owner]:11})
    const writes = []
    let now = 10000
    let later = []
    let fail = false
    for (const lamp of config.lights) {
        values[onKey(lamp)] = true
        if (lamp.levels) values[levelKey(lamp)] = 67
    }
    function match(p) {
        const v = values[p.id]
        switch (p.operator) {
            case '=': return v===p.v1
            case '!=': return v!==p.v1
            case '<=': return v<=p.v1
            case '>': return v>p.v1
            case 'between': return p.v1<=v && v<=p.v2
            default: throw Error(p.operator)
        }
    }
    function change(id,value) {
        if (values[id]===value) return
        values[id]=value
        for (const n of nodes.filter(t=>t.type==='varChange' && t.props.id===id && match(t.props))) fire(n)
    }
    function num(elements) {
        const expr = elements.map(e=>e.type==='var'?values[e.id]:e.value).join('').replace('now()',now)
        const parts = /^(\-?\d+)(?:([+-])(\d+))?$/.exec(expr)
        assert(parts, '无法模拟数值表达式')
        return Number(parts[1]) + (parts[2]==='-'?-1:1)*Number(parts[3]||0)
    }
    function fire(n,pin='output') {
        for (const ep of n.outputs[pin]) {
            const id = ep.split('.')[0]
            const node = nodes.find(t=>t.id===id)
            const p = node.props
            const key = p.did+':'+p.siid+':'+p.piid
            switch (node.type) {
                case 'signalOr': break
                case 'varSetNumber': change(p.id,num(p.elements)); break
                case 'varGet': fire(node,match(p)?'output':'output2'); continue
                case 'deviceGetSetVar':
                    if (!fail) change(p.id,Number(values[key]))
                    break
                case 'deviceOutput':
                    values[key] = Object.hasOwn(p,'value')?p.value:values[p.id]
                    writes.push([key,values[key]])
                    break
                case 'delay': later.push({at:now+p.timeout,node}); continue
                default: throw Error(node.type)
            }
            fire(node)
        }
    }
    function event(name) {
        const source=nodes.find(n=>n.type==='deviceInput' && n.props.arguments[0].v1==='cinema.'+name)
        assert(source)
        fire(source)
    }
    function advance(ms) {
        const end=now+ms
        while (later.length) {
            later.sort((a,b)=>a.at-b.at)
            if (later[0].at>end) break
            const {at,node}=later.shift()
            now=at
            fire(node)
        }
        now=end
        fire(nodes.find(n=>n.type==='loop'))
    }
    return {values,writes,change,event,advance,failReads(){fail=true}}
}
const lit = (s,name) => lights.forEach(l=>assert.equal(s.values[levelKey(l)],l.levels[name]))
const curtains = s => s.writes.filter(([key])=>config.curtains.some(c=>key.startsWith(root[c.device].did+':')))
{
    const s=state()
    s.event('pause');s.event('resume');s.event('credits');s.event('stop')
    assert.equal(s.writes.length,0)
    s.event('start');s.advance(1500);lit(s,'play')
    assert.equal(curtains(s).length,config.curtains.length)
    const size=s.writes.length
    s.event('start');s.event('heartbeat');s.event('resume')
    assert.equal(s.writes.length,size)
    s.event('pause');lit(s,'pause')
    s.event('resume');s.advance(1200);lit(s,'play')
    s.event('credits');s.advance(2400);lit(s,'credits')
    s.event('start');s.advance(1200);lit(s,'play')
    s.event('stop')
    assert.equal(s.values.phase,0)
    assert.equal(s.values[g.mode],2)
    assert.equal(s.values[g.owner],11)
    for (const l of lights) assert.equal(s.values[levelKey(l)],67)
    for (const l of config.lights) assert.equal(s.values[onKey(l)],true)
    assert.equal(curtains(s).length,config.curtains.length)
}
{
    const s=state()
    s.event('kids');s.advance(1000);lit(s,'kids')
    s.event('pause');s.event('kids');lit(s,'kids')
    assert.equal(curtains(s).length,0)
    s.event('stop')
    assert.equal(curtains(s).length,0)
}
for (const change of [s=>s.change(g.owner,23),s=>s.change(g.mode,4),
    s=>s.change(g.away,1),s=>s.change(g.enabled,0),s=>s.event('release')]) {
    const s=state()
    s.event('start')
    change(s)
    const size=s.writes.length
    s.advance(2000);s.event('start');s.event('stop')
    assert.equal(s.writes.length,size,'接管后不得再改变设备')
}
{
    const s=state()
    s.event('start');s.event('pause');s.advance(2000);lit(s,'pause')
    s.event('credits');s.event('stop')
    const size=s.writes.length
    s.advance(3000)
    assert.equal(s.writes.length,size,'延时动作覆盖了手动接管或停止')
}
{
    const s=state()
    s.event('kids');s.advance(115000);s.event('heartbeat');s.advance(115000)
    assert.equal(s.values.phase,2)
    const size=s.writes.length
    s.advance(80000);s.event('stop')
    assert.equal(s.writes.length,size)
    assert.equal(s.values.phase,0)
}
{
    const s=state()
    s.failReads();s.event('start')
    s.advance(115000);s.event('heartbeat');s.advance(80000)
    assert.equal(s.values.phase,0)
    s.event('stop')
    assert.equal(s.writes.length,0)
}
{
    const s=state()
    for (const l of config.lights) s.values[onKey(l)]=false
    s.event('kids');s.event('stop')
    for (const l of config.lights) assert.equal(s.values[onKey(l)],false)
}
for (const [key,value] of [[g.away,1],[g.enabled,0],[g.mode,config.movieMode]]) {
    const s=state()
    s.change(key,value);s.event('start');s.event('kids');s.event('stop')
    assert.equal(s.writes.length,0)
}
console.log('播放、切片、儿童、接管、离家、恢复、超时与读失败模拟通过',built.summary)
