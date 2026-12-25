<script setup>
import {computed, onBeforeUnmount, onMounted, reactive, ref} from 'vue'
import {ElMessage} from 'element-plus'
import {Check, Refresh} from '@element-plus/icons-vue'
import {api,names,whKeys} from './api'
import {useTableSize} from './grid'

const emit=defineEmits(['saved'])
const seasons=['四季款','冬季款','夏季款'], methods=['全检','半检']
const fields=[{key:'seconds',label:'标准秒数'},{key:'fast',label:'允许快 %'},{key:'slow',label:'允许慢 %'}]
const {host,grid}=useTableSize()
const form=ref(null), model=reactive({minutes:null,rows:[]})
const version=ref(0), effective=ref(''), latest=ref(null), busy=ref(false),error=ref(''), conflict=ref(false)
const skuState=ref(null), skuSyncing=ref(false), skuError=ref('')
const savedShape=ref(''), confirmOpen=ref(false)
let resolveLeave=null, skuTimer=null
const snapshot=()=>JSON.stringify([model.minutes,model.rows.map(row=>[row.warehouse,row.season,...row.entries.flatMap(e=>fields.map(f=>e[f.key]??null))])])
const dirty=computed(()=>latest.value!==null && snapshot()!==savedShape.value)
const positive=[{validator:(_rule,v,cb)=>cb(Number.isFinite(v)&&v>0?undefined:new Error('请输入大于 0 的中断分钟数')),trigger:'blur'}]
function fill(data){
  latest.value=data; version.value=data.id; effective.value=data.effective_at
  model.minutes=data.break_minutes==null?null:Number(data.break_minutes)
  model.rows=whKeys.flatMap(warehouse=>seasons.map(season=>({
    warehouse, warehouseName:names[warehouse],season,
    entries:methods.map(method=>{
      const stored=data.entries.find(e=>e.warehouse===warehouse && e.season===season && e.method===method)
      return {warehouse,season,method,...Object.fromEntries(fields.map(f=>[f.key,stored?Number(stored[f.key]):null]))}
    })
  })))
  savedShape.value=snapshot()
  form.value?.clearValidate()
}
async function load(){
  busy.value=true;error.value='';conflict.value=false
  try{fill(await api('rules'))}catch(e){error.value=e.message}finally{busy.value=false}
}
function skuStatusLabel(status){return status==='ok'?'已同步':status==='running'?'同步中':status==='failed'?'同步失败':'尚未同步'}
async function loadSkuStatus(){
  try{
    skuState.value=await api('sku-sync')
    skuSyncing.value=skuState.value.status==='running'
    if(!skuSyncing.value && skuTimer){clearInterval(skuTimer);skuTimer=null}
  }catch(e){skuError.value=e.message}
}
function pollSkuStatus(){
  if(skuTimer)clearInterval(skuTimer)
  skuTimer=setInterval(loadSkuStatus,2000)
}
async function syncSku(){
  if(skuSyncing.value)return
  skuError.value='';skuSyncing.value=true
  try{await api('sku-sync',{}, {method:'POST'});ElMessage.info('SKU 基础数据同步已开始');pollSkuStatus()}
  catch(e){skuSyncing.value=false;skuError.value=e.message}
}
async function save(){
  if(busy.value || !latest.value)return false
  error.value=''
  if(!await form.value.validate().catch(()=>false))return false
  const entries=[]
  for(const row of model.rows)for(const item of row.entries){
    const present=fields.map(f=>item[f.key]!=null && Number.isFinite(item[f.key]))
    if(!present.some(Boolean))continue
    if(!present.every(Boolean) || item.seconds<=0 || item.fast<0 || item.fast>100 || item.slow<0){
      error.value=names[row.warehouse]+' · '+row.season+' · '+item.method+' 请填写完整有效的标准秒数和两个容差。'
      return false
    }
    entries.push(item)
  }
  busy.value=true
  try {
    const result=await api('rules',{}, {method:'PUT',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({base_version:version.value,break_minutes:model.minutes,entries})})
    fill(result);conflict.value=false;ElMessage.success('已保存版本 v'+result.id);emit('saved')
    return true
  }catch(e){error.value=e.message;conflict.value=e.status===409;return false}
  finally{busy.value=false}
}
function allowLeave(){
  if(busy.value)return false
  if(!dirty.value)return true
  confirmOpen.value=true
  return new Promise(resolve=>{resolveLeave=resolve})
}
function finish(leave){
  confirmOpen.value=false
  resolveLeave?.(leave);resolveLeave=null
}
function discard(){
  fill(latest.value);error.value='';finish(true)
}
async function saveLeave(){finish(await save())}
function unload(e){if(dirty.value){e.preventDefault();e.returnValue=''}}
defineExpose({allowLeave})
onMounted(()=>{load();window.addEventListener('beforeunload',unload)})
onMounted(()=>{loadSkuStatus()})
onBeforeUnmount(()=>{window.removeEventListener('beforeunload',unload);resolveLeave?.(false);if(skuTimer)clearInterval(skuTimer)})
</script>
<template><section class="view rules-view" aria-label="作业标准维护">
  <el-form ref="form" :model="model" class="panel rule-settings" @submit.prevent="save">
    <div class="section-heading"><h2>作业判定规则</h2><div class="heading-actions">
      <el-button type="primary" plain :icon="Refresh" :loading="skuSyncing" @click="syncSku">同步 SKU 基础数据</el-button>
      <el-button type="primary" :icon="Check" :loading="busy" :disabled="!latest || !dirty" native-type="submit">保存新版本</el-button>
    </div></div>
    <div class="sku-sync-state" v-if="skuState"><el-tag size="small" :type="skuState.status==='ok'?'success':skuState.status==='failed'?'danger':skuState.status==='running'?'warning':'info'" effect="plain">SKU {{skuStatusLabel(skuState.status)}}</el-tag>
      <span v-if="skuState.collected_at">最近成功快照 {{skuState.collected_at}}</span><span v-if="skuState.total">共 {{skuState.total.toLocaleString()}} 个 SKU</span><span v-if="skuState.status==='failed'" class="failure">{{skuState.message}}</span>
    </div>
    <el-alert v-if="skuError" show-icon type="error" :closable="false" :title="skuError" />
    <div class="settings-line"><el-form-item label="共用中断线" prop="minutes" :rules="positive">
      <el-input-number v-model="model.minutes" :controls="false" :min="0" :step="0.0001" aria-label="共用中断线" placeholder="输入分钟数"/><span class="unit">分钟</span>
    </el-form-item>
    <span class="version-state"><el-tag size="small" :type="dirty?'warning':'info'" effect="plain">{{dirty?'有未保存修改':version?'v'+version:'尚未建标'}}</el-tag><span v-if="effective">{{effective.replace('T',' ').slice(0,19)}} 起生效</span></span></div>
    <small>达到中断线的间隔单列为疑似中断。各项标准保存后按北京时间生效。</small>
  </el-form>
  <el-alert v-if="error" show-icon type="error" :closable="false" :title="error"><el-button v-if="conflict||!latest" type="primary" link @click="load">{{conflict?'放弃本次修改并加载最新版本':'重试'}}</el-button></el-alert>
  <section class="panel table-panel">
    <div class="section-heading"><h2>各仓作业标准</h2><small>同项三格留空表示尚未设标</small></div>
    <div ref="host" class="grid-host">
      <vxe-table ref="grid" height="100%" :data="model.rows" :loading="busy" :auto-resize="true" :virtual-x-config="{enabled:true,gt:0}" :virtual-y-config="{enabled:true,gt:0}" :cell-config="{height:44}">
        <vxe-column field="warehouseName" title="仓库" width="90"/><vxe-column field="season" title="SKU 款型" width="100"/>
        <vxe-colgroup v-for="(m,index) in methods" :key="m" :title="m" align="center">
          <vxe-column v-for="f in fields" :key="f.key" :title="f.label" min-width="123" align="right" :show-overflow="false">
            <template #default="{row}"><el-input-number v-model="row.entries[index][f.key]" :disabled="busy" :controls="false" :min="0" :max="f.key==='fast'?100:undefined" :step="0.0001" :aria-label="[row.warehouseName,row.season,m,f.label].join(' ')" placeholder="—"/></template>
          </vxe-column>
        </vxe-colgroup>
      </vxe-table>
    </div>
  </section>
  <el-dialog v-model="confirmOpen" title="有未保存的标准修改" width="min(420px, 94vw)" append-to-body :before-close="()=>finish(false)">
    离开标准维护前，请选择如何处理本次修改。
    <template #footer><el-button @click="finish(false)">继续编辑</el-button><el-button @click="discard">放弃修改</el-button><el-button type="primary" :loading="busy" @click="saveLeave">保存并离开</el-button></template>
  </el-dialog>
</section></template>
