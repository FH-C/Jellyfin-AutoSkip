// node build.mjs /path/to/private-input.json /path/to/new-private-directory
import {readFileSync, writeFileSync, mkdirSync} from 'node:fs'
import {join, resolve, relative} from 'node:path'
import {fileURLToPath} from 'node:url'
import assert from 'node:assert/strict'
import {plan} from './graph.mjs'
import {compile} from './compiler.mjs'

const [input, out] = process.argv.slice(2)
assert(input && out, '用法 node build.mjs <私有配置.json> <新目录>')
const repo = fileURLToPath(new URL('../../', import.meta.url))
for (const path of [input,out]) {
    assert(relative(repo,resolve(path)).startsWith('..'), '请把家庭配置及产物放在仓库外')
}
const state = plan(JSON.parse(readFileSync(input, 'utf8')))
const {graph, globalIds, variables, summary} = await compile(state)
mkdirSync(out,{mode:0o700})
for (const [name, data] of Object.entries({empty:{...graph,nodes:[]},rule:graph,variables,globals:globalIds,summary})) {
    writeFileSync(join(out, name+'.json'), JSON.stringify(data,null,2)+'\n', {mode:0o600,flag:'wx'})
}
console.log(summary)
