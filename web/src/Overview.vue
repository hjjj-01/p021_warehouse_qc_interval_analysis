<script setup>
import {computed, onMounted, reactive, ref, watch} from 'vue'
import {Box, CircleCheck, Timer, Stopwatch, Search, ArrowDown} from '@element-plus/icons-vue'
import {api, names, fmt, judged} from './api'
import {useTableSize, pageSizes} from './grid'
import WarehouseCard from './WarehouseCard.vue'

const props = defineProps({context:Object, active:Boolean, revision:Number})
defineEmits(['detail'])
const defaults = () => ({day:props.context.yesterday, warehouse:'', search:''})
const draft = reactive(defaults()), applied = ref(defaults())
const basis = ref('past'), data = ref(null), error = ref(''), loading = ref(false)
const page = ref(1), size = ref(10), showWarehouses = ref(!window.matchMedia('(max-width:720px)').matches)
const {host, grid} = useTableSize()
let request = 0, loadedRevision = -1
async function load() {
  const id = ++request, requestedRevision = props.revision
  loading.value = true; error.value = ''
  try {
    // Employee filtering is local so the warehouse coverage and totals retain their original scope.
    const {day,warehouse} = applied.value
    const result = await api('summary', {day, warehouse})
    if (id === request) {data.value = result; loadedRevision = requestedRevision}
  } catch (e) {if (id === request) {error.value = e.message; data.value = null}}
  finally {if (id === request) loading.value = false}
}
function query() {
  applied.value = {...draft, day:draft.day || props.context.yesterday, search:draft.search.trim()}
  draft.day = applied.value.day; page.value = 1
  load()
}
function reset() {Object.assign(draft, defaults()); query()}
watch(() => [props.active, props.revision], () => {
  if (props.active && loadedRevision !== props.revision) load()
})
onMounted(load)
const coverage = computed(() => (data.value?.coverage || []).filter(c => data.value.warehouses[c.warehouse] && (!applied.value.warehouse || c.warehouse === applied.value.warehouse)))
const people = computed(() => {
  const term = applied.value.search.toLowerCase()
  return (data.value?.employees || []).filter(e => (e.employee_name || '').toLowerCase().includes(term)).map(e => {
    const counts=e[basis.value], eligible=judged(counts)
    return {...e, warehouseName:names[e.warehouse], eligible, rate:eligible ? (counts['正常']/eligible*100).toFixed(1)+'%' : '—',
      fast:counts['偏快'], slow:counts['偏慢'], paused:counts['疑似中断']}
  })
})
const visibleRows = computed(() => people.value.slice((page.value-1)*size.value,page.value*size.value))
const metrics = computed(() => {
  const sums = [0,0,0,0]
  for (const group of Object.values(data.value?.warehouses || {})) {
    const c = group[basis.value]
    sums[0]+=group.scans; sums[1]+=judged(c); sums[2]+=c['偏快']; sums[3]+=c['偏慢']
  }
  return [
    ['扫描件数',Box,'primary'],['可判定件数',CircleCheck,'success'],
    ['偏快待复核',Stopwatch,'danger'],['偏慢待复核',Timer,'warning']
  ].map(([label,icon,type],i) => ({label,icon,type,value:coverage.value.some(c=>c.revision) ? fmt(sums[i]) : '—'}))
})
const afterYesterday = value => {
  const [y,m,d] = props.context.yesterday.split('-').map(Number)
  return value > new Date(y,m-1,d,23,59,59)
}
function changeSize(value) {size.value=value;page.value=1}
</script>
<template>
<section class="view overview-view" aria-label="仓库与员工作业汇总">
  <el-form :model="draft" inline size="small" class="filters panel" @submit.prevent="query">
    <el-form-item prop="day"><el-date-picker v-model="draft.day" type="date" value-format="YYYY-MM-DD" aria-label="作业日期" placeholder="作业日期" :disabled-date="afterYesterday" :clearable="false"/></el-form-item>
    <el-form-item prop="warehouse"><el-select v-model="draft.warehouse" aria-label="仓库" placeholder="全部仓库" clearable><el-option v-for="(n,k) in names" :key="k" :value="k" :label="n"/></el-select></el-form-item>
    <el-form-item prop="search"><el-input v-model="draft.search" aria-label="员工姓名" placeholder="员工姓名" clearable/></el-form-item>
    <el-form-item class="actions"><el-button type="primary" :icon="Search" native-type="submit">查询</el-button><el-button @click="reset">重置</el-button></el-form-item>
  </el-form>
  <el-alert v-if="!context.hub_configured" type="info" show-icon :closable="false" title="尚未配置中台连接，已保存的批次仍可查询。"/>
  <el-alert v-if="error" type="error" show-icon :closable="false" :title="error"><el-button link type="primary" @click="load">重试</el-button></el-alert>
  <section class="panel summary-panel">
    <div class="section-heading"><h2>作业概览</h2><el-radio-group v-model="basis" size="small" aria-label="统计标准"><el-radio-button value="past">作业当时</el-radio-button><el-radio-button value="current">当前标准</el-radio-button></el-radio-group></div>
    <div class="metric-grid"><div v-for="m in metrics" :key="m.label" class="metric"><span class="metric-icon" :class="m.type"><el-icon :size="18"><component :is="m.icon"/></el-icon></span><div><span>{{m.label}}</span><strong>{{m.value}}</strong></div></div></div>
  </section>
  <section class="panel coverage-panel">
    <div class="section-heading"><h2>仓库采集情况</h2><el-button link type="primary" size="small" :aria-expanded="showWarehouses" @click="showWarehouses=!showWarehouses">{{showWarehouses?'收起':'展开'}}<el-icon :class="{up:showWarehouses}"><ArrowDown/></el-icon></el-button></div>
    <div v-if="showWarehouses" class="warehouse-grid"><WarehouseCard v-for="c in coverage" :key="c.warehouse" :part="c" :basis="basis" :counts="data.warehouses[c.warehouse]" @detail="$emit('detail',{day:applied.day,warehouse:c.warehouse,employee:''})"/></div>
  </section>
  <section class="panel table-panel">
    <div class="section-heading"><h2>员工作业汇总</h2></div>
    <div ref="host" class="grid-host">
      <vxe-table ref="grid" height="100%" :data="visibleRows" :loading="loading" :auto-resize="true" :virtual-x-config="{enabled:true,gt:0}" :virtual-y-config="{enabled:true,gt:0}" :empty-text="error?'读取失败':applied.search?'未匹配到员工':'暂无员工扫描记录'">
        <vxe-column field="name" title="员工" min-width="110"/>
        <vxe-column field="employee_id" title="员工编号" min-width="120"/>
        <vxe-column field="warehouseName" title="仓库" min-width="95"/>
        <vxe-column field="scans" title="扫描件数" min-width="90" align="right"/>
        <vxe-column field="eligible" title="可判定" min-width="85" align="right"/>
        <vxe-column field="rate" title="正常率" min-width="85" align="right"/>
        <vxe-column field="fast" title="偏快" min-width="75" align="right"/>
        <vxe-column field="slow" title="偏慢" min-width="75" align="right"/>
        <vxe-column field="paused" title="疑似中断" min-width="90" align="right"/>
        <vxe-column field="changed" title="判定变化" min-width="90" align="right"/>
        <vxe-column title="操作" fixed="right" width="68" align="center"><template #default="{row}"><el-button link type="primary" @click="$emit('detail',{day:applied.day,warehouse:row.warehouse,employee:row.employee_id,employee_name:row.employee_name})">详情</el-button></template></vxe-column>
      </vxe-table>
    </div>
    <el-pagination background size="small" v-model:current-page="page" :page-size="size" :page-sizes="pageSizes" :total="people.length" layout="total, sizes, prev, pager, next, jumper" @update:page-size="changeSize"/>
  </section>
</section>
</template>
