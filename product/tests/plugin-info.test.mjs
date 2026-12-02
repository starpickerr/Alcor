import test from 'node:test'
import assert from 'node:assert/strict'
import {pluginScope} from '../../packages/dsh-alcor-plugin-information/src/scope.js'

test('product scope follows actual integration and preserves unknown variants', () => {
  assert.equal(pluginScope('@starpickerr/dsh-alcor-secretary')[0],'Alcor')
  assert.equal(pluginScope('@starpickerr/dsh-email')[0],'两边共用')
  assert.match(pluginScope('dsh-onebot-qq',{version:'0.9.19-alcor.18'})[1],/已连接/)
  assert.equal(pluginScope('dsh-onebot-qq',{version:'0.9.19'})[0],'范围未声明')
  assert.equal(pluginScope('@alcor/unknown')[0],'范围未声明')
  assert.equal(pluginScope('shell')[0],'范围未声明')
  assert.equal(pluginScope('shell',{item:true})[0],'两边共用')
})
