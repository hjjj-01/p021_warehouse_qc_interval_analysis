<script setup>
import {computed, onBeforeUnmount, onMounted, reactive, ref, watch} from 'vue'
import {Search, ArrowDown, Download} from '@element-plus/icons-vue'
import {api, names, fmt, clock, statusLabel} from './api'
import {useTableSize, pageSizes} from './grid'

const props=defineProps({context:Object,active:Boolean,revision:Number,drill:Object})
const defaults=()=>({employee:'',employee_name:'',sku:'',warehouse:'',range:[props.context.yesterday,props.context.yesterday],basis:'past',status:''})
const draft=reactive(defaults()), applied=ref(defaults()), changed=ref(false)
const data=ref(null), loading=ref(false), error=ref(''), page=ref(1), size=ref(20), exporting=ref(false)
const selected=ref(null), drawer=ref(false), expanded=ref(false)
const rangeAnchor=ref(null)
const media=window.matchMedia('(max-width:1150px)'), compact=ref(media.matches)
const resize=()=>{compact.value=media.matches}
const {host,grid}=useTableSize()
let sequence=0, loadedRevision=-1
async function load(){
  const id=++sequence, rev=props.revision
  loading.value=true;error.value=''
  try{
    const result=await api('details',{...applied.value,changed:changed.value,page:page.value,size:size.value})
    if(id===sequence){data.value=result;loadedRevision=rev}
  }catch(e){if(id===sequence){error.value=e.message;data.value=null}}
  finally{if(id===sequence)loading.value=false}
}
async function exportExcel(){
  exporting.value=true
  try{
    const url=new URL('api/details/export',document.baseURI)
    for(const [key,value] of Object.entries({...applied.value,changed:changed.value})){
      if(value!=='' && value!=null) url.searchParams.set(key,value)
    }
    const response=await fetch(url,{cache:'no-store'})
    if(!response.ok){
      const problem=await response.json().catch(()=>({}))
      throw new Error(typeof problem.detail==='string'?problem.detail:'导出失败，请重试。')
    }
    const blob=await response.blob()
    const disposition=response.headers.get('content-disposition')||''
    const encoded=disposition.match(/filename\*=UTF-8''([^;]+)/i)
    const filename=encoded?decodeURIComponent(encoded[1]):'员工明细.xlsx'
    const link=document.createElement('a')
    link.href=URL.createObjectURL(blob);link.download=filename;link.click();URL.revokeObjectURL(link.href)
  }catch(e){error.value=e.message}
  finally{exporting.value=false}
}
function query(){
  const range=draft.range?.length===2 ? draft.range : [props.context.yesterday,props.context.yesterday]
  draft.range=range
  applied.value={employee:draft.employee,employee_name:draft.employee ? '' : draft.employee_name.trim(),sku:draft.sku.trim(),warehouse:draft.warehouse,start:range[0],end:range[1],basis:draft.basis,status:draft.status}
  page.value=1
  load()
}
function reset(){Object.assign(draft,defaults());changed.value=false;expanded.value=false;query()}
function changePage(value){if(page.value!==value){page.value=value;load()}}
function changeSize(value){size.value=value;page.value=1;load()}
function show(row){selected.value=row;drawer.value=true}
watch(()=>props.drill, value=>{
  if(!value)return
  const next={...value}
  const range=next.start&&next.end?[next.start,next.end]:next.day?[next.day,next.day]:null
  delete next.day;delete next.start;delete next.end
  Object.assign(draft,defaults(),next,{range:range||defaults().range});changed.value=false;expanded.value=false;query()
}, {immediate:true})
watch(()=>[props.active,props.revision],()=>{if(props.active && loadedRevision!==props.revision && !loading.value)load()})
onMounted(()=>{media.addEventListener('change',resize);if(!props.drill)load()})
onBeforeUnmount(()=>media.removeEventListener('change',resize))
const coverage=computed(()=>(data.value?.coverage||[]).filter(c=>c.sync_enabled!==false && (!applied.value.warehouse || c.warehouse===applied.value.warehouse) && c.status!=='ok'))
const issues=computed(()=>coverage.value.map(c=>c.name+' · '+(c.message||'待采集')+(c.revision?'（显示上次完整批次）':'')).join('　 /　'))
const rows=computed(()=>(data.value?.items||[]).map(r=>({...r, person:r.employee_name||r.employee_id, warehouseName:names[r.warehouse], intervalText:fmt(r.interval)})))
const hasFilters=computed(()=>applied.value.employee_name || applied.value.employee || applied.value.sku || applied.value.status || changed.value)
const moreCount=computed(()=>Number(!!draft.sku)+Number(!!draft.status)+Number(draft.basis!=='past'))
const dateText=value=>value.getFullYear()+'-'+String(value.getMonth()+1).padStart(2,'0')+'-'+String(value.getDate()).padStart(2,'0')
const onRangeCalendarChange=value=>{rangeAnchor.value=value?.[0]||null}
const onRangeChange=value=>{if(value?.length===2)rangeAnchor.value=null}
const disabledDate=value=>{
  if(dateText(value)>props.context.yesterday)return true
  if(!rangeAnchor.value)return false
  return Math.abs((new Date(dateText(value))-new Date(rangeAnchor.value)) / 86400000)>30
}
const tagType=status=>({'正常':'success','偏快':'danger','偏慢':'warning','疑似中断':'primary'}[status]||'info')
function range(r){return r.low==null?'—':fmt(r.low)+'–'+fmt(r.high)+' 秒'}
</script>
<template><section class="view detail-view" aria-label="员工逐件扫描明细">
  <el-form :model="draft" inline size="small" class="filters panel" @submit.prevent="query">
    <el-form-item prop="employee_name"><el-input v-model="draft.employee_name" aria-label="员工姓名" placeholder="员工姓名" clearable @input="draft.employee=''"/></el-form-item>
    <el-form-item prop="warehouse"><el-select v-model="draft.warehouse" aria-label="仓库" placeholder="全部仓库" clearable @change="draft.employee=''"><el-option v-for="(n,k) in names" :key="k" :label="n" :value="k"/></el-select></el-form-item>
    <el-form-item prop="range"><el-date-picker v-model="draft.range" type="daterange" value-format="YYYY-MM-DD" range-separator="至" start-placeholder="开始日期" end-placeholder="结束日期" :clearable="false" :disabled-date="disabledDate" aria-label="作业日期范围" @calendar-change="onRangeCalendarChange" @change="onRangeChange"/></el-form-item>
    <el-form-item v-show="!compact||expanded" prop="sku"><el-input v-model="draft.sku" aria-label="SKU" placeholder="完整 SKU" clearable/></el-form-item>
    <el-form-item v-show="!compact||expanded" prop="basis"><el-select v-model="draft.basis" aria-label="筛选口径"><el-option label="作业当时" value="past"/><el-option label="当前标准" value="current"/></el-select></el-form-item>
    <el-form-item v-show="!compact||expanded" prop="status"><el-select v-model="draft.status" aria-label="判定" placeholder="全部判定" clearable><el-option v-for="s in context.statuses" :key="s" :value="s" :label="statusLabel(s)"/></el-select></el-form-item>
    <el-form-item class="actions"><el-button type="primary" native-type="submit" :icon="Search">查询</el-button><el-button @click="reset">重置</el-button><el-button v-if="compact" link type="primary" @click="expanded=!expanded">{{expanded?'收起筛选':'更多筛选'}}{{moreCount?' ('+moreCount+')':''}}<el-icon><ArrowDown/></el-icon></el-button></el-form-item>
  </el-form>
  <el-alert v-if="issues" type="info" show-icon :closable="false" :title="issues"/>
  <el-alert v-if="error" type="error" show-icon :closable="false" :title="error"><el-button link type="primary" @click="load">重试</el-button></el-alert>
  <section class="panel table-panel"><div class="section-heading"><h2>逐件扫描记录</h2><div class="detail-actions"><el-checkbox v-model="changed" @change="page=1;load()">只看判定变化</el-checkbox><el-button size="small" type="primary" plain :icon="Download" :loading="exporting" @click="exportExcel">导出 Excel</el-button></div></div>
  <div ref="host" class="grid-host">
    <vxe-table ref="grid" height="100%" :data="rows" :loading="loading" :auto-resize="true" :virtual-x-config="{enabled:true,gt:0}" :virtual-y-config="{enabled:true,gt:0}" :empty-text="error?'读取失败':hasFilters?'暂无符合条件的扫描记录':'暂无扫描记录'">
      <vxe-column field="person" title="员工" min-width="100"/><vxe-column field="warehouseName" title="仓库" min-width="85"/>
      <vxe-column field="sku" title="本件 SKU" min-width="125"/>
      <vxe-column field="sku_name" title="SKU中文名称" min-width="200"><template #default="{row}">{{row.sku_name || '—'}}</template></vxe-column>
      <vxe-column field="season" title="款型" width="80"><template #default="{row}">{{row.season||'缺款型'}}</template></vxe-column>
      <vxe-column field="method" title="检验方式" width="82"><template #default="{row}">{{row.method||'缺检验方式'}}</template></vxe-column>
      <vxe-column title="本次扫描" min-width="110"><template #default="{row}">{{clock(row.scanned_at)}}</template></vxe-column>
      <vxe-column title="下次扫描" min-width="110"><template #default="{row}">{{clock(row.next_at)}}</template></vxe-column>
      <vxe-column field="intervalText" title="间隔（秒）" width="94" align="right"/>
      <template v-for="[key,label] in [['past','当时'],['current','当前']]" :key="key">
        <vxe-column :title="label+'判定'" min-width="125"><template #default="{row}"><el-tag size="small" :type="tagType(row[key].status)">{{statusLabel(row[key].status)}}</el-tag></template></vxe-column>
        <vxe-column :title="label+'正常区间'" min-width="115"><template #default="{row}">{{range(row[key])}}</template></vxe-column>
      </template>
      <vxe-column fixed="right" align="center" title="操作" width="66"><template #default="{row}"><el-button type="primary" link @click="show(row)">详情</el-button></template></vxe-column>
    </vxe-table>
  </div>
  <el-pagination background size="small" :current-page="page" :page-size="size" :total="data?.total||0" :page-sizes="pageSizes" layout="total, sizes, prev, pager, next, jumper" @update:current-page="changePage" @update:page-size="changeSize"/>
  </section>
  <el-drawer v-model="drawer" title="扫描证据" size="min(640px, 95vw)" destroy-on-close append-to-body>
    <template v-if="selected">
      <el-descriptions :column="1" border title="扫描流水">
        <el-descriptions-item label="员工">{{selected.person}} · {{selected.employee_id}} · {{selected.warehouseName}}</el-descriptions-item>
        <el-descriptions-item label="本件">{{selected.sku}} · {{selected.season||'缺款型'}} · {{selected.method||'缺检验方式'}}</el-descriptions-item>
        <el-descriptions-item label="SKU中文名称">{{selected.sku_name || '—'}}</el-descriptions-item>
        <el-descriptions-item label="本次扫描">{{selected.scanned_at?.replace('T',' ')}} · 流水 {{selected.event_id}}</el-descriptions-item>
        <el-descriptions-item label="下次扫描">{{selected.next_at?.replace('T',' ')||'—'}}<template v-if="selected.next_at"> · 流水 {{selected.next_event_id||'同刻多笔'}} · SKU {{selected.next_sku||'顺序待核实'}}</template></el-descriptions-item>
        <el-descriptions-item label="作业间隔">{{selected.intervalText}}{{selected.interval!=null?' 秒':''}}</el-descriptions-item>
      </el-descriptions>
      <el-descriptions v-for="[key,label] in [['past','作业当时标准'],['current','当前标准']]" :key="key" :column="1" border :title="label">
        <el-descriptions-item label="判定"><el-tag :type="tagType(selected[key].status)">{{statusLabel(selected[key].status)}}</el-tag> {{selected[key].reason}}</el-descriptions-item>
        <el-descriptions-item label="规则版本">{{selected[key].version?'v'+selected[key].version:'尚无适用版本'}}</el-descriptions-item>
        <el-descriptions-item label="标准秒数">{{fmt(selected[key].seconds)}}</el-descriptions-item>
        <el-descriptions-item label="正常区间">{{range(selected[key])}}</el-descriptions-item>
        <el-descriptions-item label="中断线（分钟）">{{fmt(selected[key].break_minutes)}}</el-descriptions-item>
      </el-descriptions>
    </template>
  </el-drawer>
</section></template>
