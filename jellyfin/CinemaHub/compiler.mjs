// Offline only. Use the same typed shortcut synthesis and graph validators as xgg 3.5.0、3.6.2.
import {createRequire} from 'node:module'
import {existsSync, realpathSync} from 'node:fs'
import {delimiter, join} from 'node:path'
import {pathToFileURL} from 'node:url'
import assert from 'node:assert/strict'

const entry = process.env.XGG_NODE_ENTRY || process.env.PATH.split(delimiter)
    .map(dir => join(dir, 'xgg')).find(existsSync)
assert(entry, '请安装 xgg 3.5.0、3.6.2，或用 XGG_NODE_ENTRY 指定 dist/cli.js')
const require = createRequire(realpathSync(entry))
const corePath = require.resolve('@eyaeya/xgg-core')
const core = await import(pathToFileURL(corePath))
assert(['3.5.0','3.6.2'].includes(core.VERSION), '请核实对应版本的 xgg 卡片契约')
const {layoutGraph} = await import(new URL('./usecases/layout-graph.js', pathToFileURL(corePath)))
const {DeviceSpecSchema} = await import(new URL('./schemas/device-spec.js', pathToFileURL(corePath)))

export async function compile(plan) {
    const {id, cards, edges, variables, globalIds, devices} = plan
    const cfg = {id, uiType: 'test', enable: false, userData: {
        name: '客厅影院 · 播放联动', version: 0, lastUpdateTime: 0,
        transform: {x: 0, y: 0, scale: 1, rotate: 0},
    }}
    const vars = {global: {}, ['R' + id]: {}}
    for (const name of globalIds) vars.global[name] = {type: 'number', value: 0, userData:{name}}
    for (const [name, value] of Object.entries(variables)) {
        vars['R'+id][name] = {type: 'number', value, userData: {name: 'Cinema ' + name}}
    }
    const specs = new Map()
    const devList = Object.create(null)
    for (const [name, device] of Object.entries(devices)) {
        const spec = DeviceSpecSchema.parse(device.spec)
        if (specs.has(spec.type)) assert.deepEqual(specs.get(spec.type), spec)
        specs.set(spec.type, spec)
        assert(device.did && !devList[device.did], '设备重复或缺少 did')
        devList[device.did] = {
            name, urn: spec.type, model: device.model || name, modelName: name,
            roomName: '', roomId: '', icon: '', online: true, specV2Access: true,
            specV3Access: false, pushAvailable: device.pushAvailable === true,
        }
    }
    const getDeviceSpec = async urn => {
        assert(specs.has(urn), '缺少规格')
        return specs.get(urn)
    }
    // Each card is compiled on an empty in-memory canvas. No real session, network
    // transport, gateway state, snapshot directory or external spec lookup is used.
    const identity = {host:'http://offline.invalid', agentStartedAt:'fixture', socketPath:''}
    const nodes = []
    const deps = {
        baseUrl: identity.host,
        store: {read: async () => identity},
        ipcClient: () => ({
            close() {},
            async request(method, params) {
                switch (method) {
                    case '$ping': return identity
                    case '$mutation.acquire': return {leaseId:'offline'}
                    case '$mutation.release': return {}
                    case '/api/getGraphList': return [cfg]
                    case '/api/getGraph': return {id, nodes:[]}
                    case '/api/getDevList': return {devList}
                    case '/api/getVarList': return vars[params.scope]
                    case '/api/setGraph':
                        assert.equal(params.cfg.enable, false)
                        assert.equal(params.nodes.length, 1)
                        nodes.push(params.nodes[0])
                        return {}
                    default: throw Error('不支持的离线请求 ' + method)
                }
            },
        }),
    }
    for (const shortcut of cards) {
        try { await core.addNode({ruleId:id, shortcut, getDeviceSpec}, deps) }
        catch (err) { throw Error(shortcut.id + ' ' + shortcut.type + ' ' + err.message, {cause:err}) }
    }
    const index = new Map(nodes.map(n => [n.id, n]))
    assert.equal(index.size, cards.length)
    for (const {from, pin, to, input} of edges) {
        const target = index.get(to)
        assert(Object.hasOwn(target.inputs, input), to + '.' + input)
        index.get(from).outputs[pin].push(to + '.' + input)
    }
    const positions = layoutGraph({nodes:nodes.map(n => ({id:n.id, ...n.cfg.pos})), edges})
    for (const node of nodes) Object.assign(node.cfg.pos, positions[node.id])
    const graph = {id, nodes, cfg}
    const listAvailVars = async () => Object.entries(vars).flatMap(([scope, entries]) =>
        Object.keys(entries).map(id => ({id, scope, type:'number'})))
    const issues = [
        ...await core.validateGraph({graph, getDeviceSpec, getDevice:async did => devList[did],
            listAvailVars, requireCanonicalDeviceOutputVariableRefs:true}),
        ...core.lintGraph({graph, devices:devList, strict:true}),
        ...core.checkReachability(nodes),
    ]
    if (issues.length) throw Error('规则校验未通过 ' + JSON.stringify(issues.slice(0,5)))
    return {graph, variables:vars['R'+id], globalIds, summary:{
        nodes:nodes.length, edges:edges.length, errors:0, warnings:0, enabled:false,
    }}
}
