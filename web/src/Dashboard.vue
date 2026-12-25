<script setup>
import {computed, reactive, ref, watch} from 'vue'
import {ArrowDown, ArrowUp, Search, Refresh, WarningFilled, TrendCharts, User, Box, Sort} from '@element-plus/icons-vue'
import {api, fmt, names} from './api'

const props = defineProps({context:Object, active:Boolean, revision:Number})
const defaultRangeStart = (() => {
  const day = new Date(props.context.today + 'T00:00:00')
  day.setDate(day.getDate() - 30)
  return [day.getFullYear(), String(day.getMonth() + 1).padStart(2, '0'), String(day.getDate()).padStart(2, '0')].join('-')
})()
const filters = reactive({range:[defaultRangeStart, props.context.today], warehouse:''})
const data = ref(null), employees = ref({items:[],total:0}), skus = ref({items:[],total:0})
const employeePage = ref(1), skuPage = ref(1), loading = ref(false), error = ref('')
const employeeSearch = ref(''), skuSearch = ref('')
const rangeAnchor = ref(null)
const selectedEmployee = ref(null), employeeTrend = ref(null), trendLoading = ref(false)
const hoveredTrend = ref(null)
const selectedAlert = ref(null), alertDetails = ref({items:[], total:0}), alertDetailsPage = ref(1), alertDetailsLoading = ref(false)
const employeeDetails = ref({items:[], total:0}), employeeDetailsPage = ref(1), employeeDetailsLoading = ref(false)
const selectedSku = ref(null), skuDetails = ref({items:[], total:0, start:null, end:null}), skuDetailsPage = ref(1), skuDetailsLoading = ref(false)
const sort = reactive({by:'scans', order:'desc'})
const skuSort = reactive({by:'anomaly_rate', order:'desc'})
const pageSize = 10

const selectedStart = computed(() => filters.range?.[0] || props.context.today)
const selectedEnd = computed(() => filters.range?.[1] || selectedStart.value)
const selectedAlertDay = computed(() => data.value?.alert_day || selectedStart.value)
const selectedRangeLabel = computed(() => selectedStart.value === selectedEnd.value
  ? selectedEnd.value
  : `${selectedStart.value} 至 ${selectedEnd.value}`)
const cards = computed(() => {
  const m = data.value?.metric || {}
  return [
    {label:'扫描件数', value:fmt(m.scans), class:'primary', icon:Box},
    {label:'可判定件数', value:fmt(m.eligible), class:'success', icon:TrendCharts},
    {label:'正常率', value:m.eligible ? m.normal_rate + '%' : '—', class:'success', icon:User},
    {label:'异常率', value:m.eligible ? m.anomaly_rate + '%' : '—', class:'danger', icon:WarningFilled},
    {label:'当前预警员工', value:fmt((data.value?.alerts||[]).filter(a=>a.status==='active').length), class:'warning', icon:WarningFilled}
  ]
})
const warehouseSeries = computed(() => Object.keys(names)
  .filter(key => (data.value?.warehouse_trend || []).some(row=>row.warehouse===key))
  .map(key => ({key, name:names[key], rows:(data.value?.warehouse_trend || []).filter(row=>row.warehouse===key)})))
const chartRows = rows => Array.isArray(rows?.[0]) ? rows.flat() : (rows || [])
const chartScale = rows => {
  const values = chartRows(rows).map(row => row.normal_rate).filter(value => value != null)
  if (!values.length) return {min:0, max:100, step:25}
  const low = Math.min(...values), high = Math.max(...values)
  const span = Math.max(1, high - low)
  const step = span <= 10 ? 2 : span <= 25 ? 5 : 10
  const min = Math.max(0, Math.floor((low - step) / step) * step)
  const max = Math.min(100, Math.ceil((high + step) / step) * step)
  return {min, max:Math.max(min + step, max), step}
}
const chartTicks = rows => {
  const scale = chartScale(rows)
  const result = []
  for (let value = scale.max; value >= scale.min; value -= scale.step) result.push(value)
  return result
}
const chartY = (value, rows) => {
  const scale = chartScale(rows)
  return 95 - ((value - scale.min) / Math.max(1, scale.max - scale.min)) * 80
}
const chartPoints = (rows, scaleRows = rows, xDays = null) => {
  if (!rows.some(row => row.normal_rate != null)) return ''
  return rows.map((row,index) => row.normal_rate == null ? null :
    ((xDays ? xDays.indexOf(row.day) : index) / Math.max(1, (xDays || rows).length-1))*100 + ',' + chartY(row.normal_rate, scaleRows)).filter(Boolean).join(' ')
}
const trendDays = computed(() => [...new Set(warehouseSeries.value.flatMap(line => line.rows.map(row => row.day)))])
const warehouseChartRows = computed(() => warehouseSeries.value.flatMap(line => line.rows))
const employeeTrendPoints = computed(() => chartPoints(employeeTrend.value?.series || []))
const normalRange = row => row?.normal_low_seconds == null || row?.normal_high_seconds == null
  ? '—'
  : fmt(row.normal_low_seconds) + '–' + fmt(row.normal_high_seconds) + ' 秒'
const skuDirectionType = direction => ({
  '整体偏快':'warning',
  '整体偏慢':'danger',
  '有快有慢':'info',
  '无偏快偏慢':'success',
}[direction] || 'info')
const trendTooltipStyle = computed(() => {
  if (!hoveredTrend.value) return {}
  const point = hoveredTrend.value
  const ratio = trendDays.value.indexOf(point.row.day) / Math.max(1, trendDays.value.length - 1)
  const top = chartY(point.row.normal_rate, warehouseChartRows.value)
  return {left: `calc(34px + ${ratio * 100}% - ${ratio * 34}px)`, top: `${top}%`}
})
const trendPointX = day => trendDays.value.indexOf(day) / Math.max(1, trendDays.value.length - 1) * 100
const trendPointY = value => chartY(value, warehouseChartRows.value)
function showTrendTooltip(line, row) {
  if (row.normal_rate == null) return
  hoveredTrend.value = {line, row}
}
const trendLabel = trend => ({improving:'变好',declining:'变差',stable:'基本稳定',insufficient:'样本不足'}[trend?.direction] || '—')
const trendType = trend => ({improving:'success',declining:'danger',stable:'info',insufficient:'warning'}[trend?.direction] || 'info')
const statuses = [{key:'normal',label:'正常'}, {key:'fast',label:'偏快'}, {key:'slow',label:'偏慢'},
  {key:'interrupted',label:'疑似中断'}, {key:'ambiguous',label:'扫码时间相同'},
  {key:'incomplete',label:'资料不全'}, {key:'missing_end',label:'缺少结束依据'}]
const warehouseMetrics = computed(() => Object.entries(data.value?.warehouse_metrics || {}).map(([key, metric]) => ({key, name:names[key], metric})))
const metricCards = computed(() => [{key:'scans',label:'扫描件数',icon:Box,class:'primary'}, {key:'eligible',label:'可判定件数',icon:TrendCharts,class:'success'},
  {key:'normal_rate',label:'正常率',icon:User,class:'success'}, {key:'anomaly_rate',label:'异常率',icon:WarningFilled,class:'danger'}])
const formatMetric = (metric, key) => key.endsWith('_rate') ? (metric.eligible ? metric[key] + '%' : '—') : fmt(metric[key])
const statusRate = (metric, key) => metric.scans ? (metric[key] / metric.scans * 100).toFixed(2) + '%' : '—'

async function load() {
  loading.value = true
  error.value = ''
  try {
    const params = {start:selectedStart.value, end:selectedEnd.value, warehouse:filters.warehouse}
    const [summary, people, sku] = await Promise.all([
      api('dashboard/summary', params),
      api('dashboard/employees', {...params, name:employeeSearch.value.trim(), page:employeePage.value, size:pageSize, sort_by:sort.by, sort_order:sort.order}),
      api('dashboard/skus', {...params, search:skuSearch.value.trim(), page:skuPage.value, size:pageSize, sort_by:skuSort.by, sort_order:skuSort.order})
    ])
    data.value = summary
    employees.value = people
    skus.value = sku
  } catch (e) {
    error.value = e.message
  } finally {
    loading.value = false
  }
}
async function showEmployee(row) {
  selectedEmployee.value = row
  employeeTrend.value = null
  trendLoading.value = true
  try {
    employeeTrend.value = await api('dashboard/employees/' + row.warehouse + '/' + encodeURIComponent(row.employee_id) + '/trend', {start:selectedStart.value, end:selectedEnd.value})
    employeeDetailsPage.value = 1
    await loadEmployeeDetails(row)
  } catch (e) {
    error.value = e.message
  } finally {
    trendLoading.value = false
  }
}
async function loadEmployeeDetails(row=selectedEmployee.value) {
  if (!row) return
  employeeDetailsLoading.value = true
  try { employeeDetails.value = await api('dashboard/employees/' + row.warehouse + '/' + encodeURIComponent(row.employee_id) + '/details', {start:selectedStart.value, end:selectedEnd.value, page:employeeDetailsPage.value, size:20}) }
  catch (e) { error.value = e.message }
  finally { employeeDetailsLoading.value = false }
}
async function showAlert(alert) {
  selectedAlert.value = alert
  alertDetailsPage.value = 1
  await loadAlertDetails()
}
async function loadAlertDetails() {
  if (!selectedAlert.value) return
  alertDetailsLoading.value = true
  try { alertDetails.value = await api('dashboard/employees/' + selectedAlert.value.warehouse + '/' + encodeURIComponent(selectedAlert.value.employee_id) + '/details', {start:selectedStart.value, end:selectedEnd.value, page:alertDetailsPage.value, size:20, include_end:true}) }
  catch (e) { error.value = e.message }
  finally { alertDetailsLoading.value = false }
}
async function showSku(row) {
  selectedSku.value = row
  skuDetailsPage.value = 1
  await loadSkuDetails()
}
async function loadSkuDetails() {
  if (!selectedSku.value) return
  skuDetailsLoading.value = true
  try {
    skuDetails.value = await api('dashboard/skus/details', {warehouse:selectedSku.value.warehouse, sku:selectedSku.value.sku, start:selectedStart.value, end:selectedEnd.value, page:skuDetailsPage.value, size:20})
  } catch (e) { error.value = e.message }
  finally { skuDetailsLoading.value = false }
}
function toggleSort(key) {
  if (sort.by === key) sort.order = sort.order === 'desc' ? 'asc' : 'desc'
  else { sort.by = key; sort.order = 'desc' }
  employeePage.value = 1
  load()
}
const sortIcon = key => sort.by === key ? (sort.order === 'desc' ? ArrowDown : ArrowUp) : Sort
const skuSortIcon = key => skuSort.by === key ? (skuSort.order === 'desc' ? ArrowDown : ArrowUp) : null
function toggleSkuSort(key) {
  if (skuSort.by === key) skuSort.order = skuSort.order === 'desc' ? 'asc' : 'desc'
  else { skuSort.by = key; skuSort.order = key === 'normal_rate' ? 'asc' : 'desc' }
  skuPage.value = 1
  load()
}
function query() {
  employeePage.value = 1
  skuPage.value = 1
  load()
}
function onRangeCalendarChange(value) {
  rangeAnchor.value = value?.[0] || null
}
function onRangeChange(value) {
  if (value?.length === 2) rangeAnchor.value = null
}
function disableRangeDate(value) {
  if (!rangeAnchor.value) return false
  const anchor = new Date(rangeAnchor.value + 'T00:00:00')
  const current = new Date(value)
  return Math.abs(current - anchor) / 86400000 > 30
}
function queryEmployees() { employeePage.value = 1; load() }
function querySkus() { skuPage.value = 1; load() }
function changeEmployeePage(value) { employeePage.value = value; load() }
function changeSkuPage(value) { skuPage.value = value; load() }
watch(() => [props.active, props.revision], ([active]) => { if (active) load() }, {immediate:true})
</script>

<template>
  <section class="view dashboard-view" aria-label="管理层看板">
    <el-form :model="filters" inline size="small" class="filters panel" @submit.prevent="query">
      <el-form-item prop="range" class="range-item"><el-date-picker v-model="filters.range" class="dashboard-range-picker" type="daterange" value-format="YYYY-MM-DD" range-separator="至" start-placeholder="开始日期" end-placeholder="结束日期" :clearable="false" :disabled-date="disableRangeDate" aria-label="看板时间范围" @calendar-change="onRangeCalendarChange" @change="onRangeChange"/></el-form-item>
      <el-form-item prop="warehouse"><el-select v-model="filters.warehouse" aria-label="看板仓库" placeholder="好春仓" clearable><el-option v-for="(name,key) in names" :key="key" :label="name" :value="key"/></el-select></el-form-item>
      <el-form-item class="actions"><el-button type="primary" :icon="Search" native-type="submit">查询</el-button><el-button :icon="Refresh" @click="query">刷新</el-button></el-form-item>
    </el-form>
    <el-alert v-if="error" type="error" show-icon :closable="false" :title="error"><el-button link type="primary" @click="load">重试</el-button></el-alert>
    <el-alert v-if="data" type="info" show-icon :closable="false" :title="'当前判定口径 · 按正常区间浮动值判断 · 核心指标含结束日期当前增量 · 员工、趋势、款号按完整作业日 · 数据范围 ' + selectedRangeLabel + ' · 预警日期 ' + selectedAlertDay"/>

    <section class="panel dashboard-section">
      <div class="section-heading"><h2>核心指标</h2><small>好春仓</small></div>
      <div class="metric-grid dashboard-metrics"><div v-for="card in metricCards" :key="card.key" class="metric-card"><div class="metric-card-title"><span class="metric-icon" :class="card.class"><el-icon :size="18"><component :is="card.icon"/></el-icon></span><b>{{card.label}}</b></div><div class="metric-card-values"><div><small>总计</small><strong>{{formatMetric(data?.metric || {}, card.key)}}</strong></div><div v-for="item in warehouseMetrics" :key="item.key"><small>{{item.name}}</small><strong>{{formatMetric(item.metric, card.key)}}</strong></div></div></div></div>
      <div v-if="data" class="status-breakdown"><div v-for="item in [{key:'metric',label:'总计'},...warehouseMetrics.map(item=>({key:item.key,label:item.name}))]" :key="item.key" class="status-group"><b>{{item.label}}</b><span v-for="status in statuses" :key="status.key">{{status.label}} {{fmt((item.key==='metric'?data.metric:data.warehouse_metrics[item.key])?.[status.key])}} <small>{{statusRate(item.key==='metric'?data.metric:data.warehouse_metrics[item.key], status.key)}}</small></span></div></div>
    </section>

    <section class="dashboard-columns">
      <section class="panel dashboard-section">
        <div class="section-heading"><h2>仓库正常率变化趋势</h2><small>所选范围内有数据的完整作业日</small></div>
        <div v-if="warehouseSeries.length" class="trend-chart">
          <div class="trend-summary"><span class="trend-summary-label">正常率趋势</span><span class="trend-summary-note">按作业日统计，悬停点位查看明细</span></div>
          <div class="chart-stage">
            <div class="chart-y-axis"><span v-for="tick in chartTicks(warehouseChartRows)" :key="tick">{{tick}}%</span></div>
            <div class="chart-plot">
              <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label="仓库正常率趋势">
              <polyline v-for="(line,index) in warehouseSeries" :key="line.key" :points="chartPoints(line.rows, warehouseChartRows, trendDays)" fill="none" :class="'chart-line line-' + index"/>
              </svg>
              <template v-for="(line,index) in warehouseSeries" :key="line.key + '-points'"><button v-for="row in line.rows.filter(item => item.normal_rate != null)" :key="line.key + row.day" type="button" class="chart-point" :class="'line-' + index" :style="{left: trendPointX(row.day) + '%', top: trendPointY(row.normal_rate) + '%'}" :aria-label="line.name + ' ' + row.day + ' 正常率 ' + row.normal_rate + '%'" @mouseenter="showTrendTooltip(line, row)" @focus="showTrendTooltip(line, row)" @mouseleave="hoveredTrend = null" @blur="hoveredTrend = null"></button></template>
              <div v-if="hoveredTrend" class="trend-tooltip" :style="trendTooltipStyle">
              <div class="trend-tooltip-head"><i :class="'legend-dot line-' + warehouseSeries.findIndex(item => item.key === hoveredTrend.line.key)"></i><b>{{hoveredTrend.line.name}}</b><span>{{hoveredTrend.row.day}}</span></div>
              <div class="trend-tooltip-rate">{{hoveredTrend.row.normal_rate}}% <small>正常率</small></div>
              <div class="trend-tooltip-grid"><span>总件数 <b>{{fmt(hoveredTrend.row.scans)}}</b></span><span>正常 <b>{{fmt(hoveredTrend.row.normal)}}</b></span><span>偏快 <b>{{fmt(hoveredTrend.row.fast)}}</b></span><span>偏慢 <b>{{fmt(hoveredTrend.row.slow)}}</b></span></div>
              </div>
            </div>
          </div>
          <div class="chart-x-axis"><span v-for="label in trendDays" :key="label" :style="{left: trendPointX(label) + '%'}">{{label.slice(5)}}</span></div>
          <div class="chart-axis-caption">作业日期</div>
          <div class="chart-y-caption">正常率</div>
          <div class="chart-legend"><span v-for="(line,index) in warehouseSeries" :key="line.key"><i :class="'legend-dot line-' + index"></i>{{line.name}}</span></div>
        </div>
        <el-empty v-else description="暂无完整作业日趋势"/>
      </section>
      <section class="panel dashboard-section alert-section">
        <div class="section-heading"><h2>当天异常预警</h2><el-tag type="warning" effect="plain">预警日期 {{selectedAlertDay}} · 异常率 ≥ 50% 且可判定 ≥ 100件</el-tag></div>
        <div v-if="data?.alerts?.length" class="alert-list">
          <div v-for="alert in data.alerts" :key="alert.warehouse + '-' + alert.employee_id" class="alert-row">
            <div class="alert-person"><strong>{{alert.employee_name || alert.employee_id}}</strong><small>{{names[alert.warehouse]}} · {{alert.eligible}}件可判定</small></div>
            <div class="alert-rate"><b>{{alert.anomaly_rate}}%</b><small>异常率</small></div>
            <div class="alert-actions"><el-button size="small" type="primary" plain @click="showAlert(alert)">查看明细</el-button><el-tag size="small" :type="alert.status==='active'?'danger':'success'">{{alert.status==='active'?'持续异常':'已恢复'}}</el-tag></div>
          </div>
        </div>
        <el-empty v-else :description="selectedAlertDay + ' 暂无预警'"/>
      </section>
    </section>

    <section class="panel dashboard-section table-panel dashboard-table">
      <div class="section-heading module-section-heading"><h2>员工作业表现</h2><div class="module-filter"><small>所选范围内完整作业日</small><el-input v-model="employeeSearch" size="small" aria-label="员工姓名筛选" placeholder="员工姓名" clearable @keyup.enter="queryEmployees" @clear="queryEmployees"/><el-button size="small" type="primary" plain @click="queryEmployees">筛选</el-button></div></div>
      <div class="dashboard-table-wrap"><table><thead><tr><th>员工</th><th>仓库</th><th>作业总数 <el-button link class="table-sort-button" :icon="sortIcon('scans')" aria-label="按作业总数排序" @click="toggleSort('scans')"/></th><th>正常数</th><th>异常数</th><th>异常率 <el-button link class="table-sort-button" :icon="sortIcon('anomaly_rate')" aria-label="按异常率排序" @click="toggleSort('anomaly_rate')"/></th><th>趋势</th><th>状态</th><th>操作</th></tr></thead>
        <tbody><tr v-for="row in employees.items" :key="row.warehouse + '-' + row.employee_id"><td><strong>{{row.employee_name || row.employee_id}}</strong><small>{{row.employee_id}}</small></td><td>{{row.warehouse_name}}</td><td>{{fmt(row.scans)}}</td><td>{{fmt(row.normal)}}</td><td>{{fmt(row.abnormal)}}</td><td>{{row.anomaly_rate == null ? '—' : row.anomaly_rate + '%'}}</td><td><el-tag :type="trendType(row.trend)">{{trendLabel(row.trend)}}</el-tag></td><td><el-tag v-if="row.alert" type="danger">预警</el-tag><span v-else>正常关注</span></td><td><el-button link type="primary" @click="showEmployee(row)">查看明细</el-button></td></tr><tr v-if="!employees.items.length"><td colspan="9" class="empty-cell">暂无员工聚合数据</td></tr></tbody>
      </table></div>
      <el-pagination background size="small" :current-page="employeePage" :page-size="pageSize" :total="employees.total" layout="total, prev, pager, next" @update:current-page="changeEmployeePage"/>
    </section>

    <section class="panel dashboard-section table-panel dashboard-table">
      <div class="section-heading module-section-heading"><h2>异常款号分析</h2><div class="module-filter"><small>所选范围内可判定件数至少100</small><el-input v-model="skuSearch" size="small" aria-label="款号筛选" placeholder="输入款号" clearable @keyup.enter="querySkus" @clear="querySkus"/><el-button size="small" type="primary" plain @click="querySkus">筛选</el-button></div></div>
      <div class="dashboard-table-wrap"><table><thead><tr><th>SKU</th><th>中文名称</th><th>仓库</th><th>款型</th><th>检验方式</th><th>可判定 <el-button link :icon="skuSortIcon('eligible')" @click="toggleSkuSort('eligible')"/></th><th>正常率 <el-button link :icon="skuSortIcon('normal_rate')" @click="toggleSkuSort('normal_rate')"/></th><th>异常件数 <el-button link :icon="skuSortIcon('abnormal')" @click="toggleSkuSort('abnormal')"/></th><th>整体倾向</th><th>异常率 <el-button link :icon="skuSortIcon('anomaly_rate')" @click="toggleSkuSort('anomaly_rate')"/></th><th>操作</th></tr></thead>
        <tbody><tr v-for="row in skus.items" :key="row.warehouse + '-' + row.sku"><td><strong>{{row.sku}}</strong></td><td>{{row.sku_name || '—'}}</td><td>{{row.warehouse_name}}</td><td>{{row.season || '—'}}</td><td>{{row.method || '—'}}</td><td>{{fmt(row.eligible)}}</td><td>{{row.normal_rate}}%</td><td>{{row.abnormal}}</td><td class="sku-direction-cell"><el-tag size="small" effect="light" :type="skuDirectionType(row.overall_direction)">{{row.overall_direction}}</el-tag></td><td><el-tag type="danger">{{row.anomaly_rate}}%</el-tag></td><td><el-button link type="primary" @click="showSku(row)">查看明细</el-button></td></tr><tr v-if="!skus.items.length"><td colspan="11" class="empty-cell">暂无达到样本量的 SKU</td></tr></tbody>
      </table></div>
      <el-pagination background size="small" :current-page="skuPage" :page-size="pageSize" :total="skus.total" layout="total, prev, pager, next" @update:current-page="changeSkuPage"/>
    </section>

    <el-dialog v-model="selectedEmployee" class="employee-details-dialog" title="员工趋势与明细" width="min(1180px, 96vw)" destroy-on-close>
      <template v-if="selectedEmployee">
        <div class="employee-summary">
          <div class="employee-summary-main"><span class="employee-avatar">{{(selectedEmployee.employee_name || selectedEmployee.employee_id || '员').slice(-1)}}</span><div><b>{{selectedEmployee.employee_name || selectedEmployee.employee_id}}</b><small>{{selectedEmployee.employee_id}}</small></div></div>
          <div class="employee-summary-stat"><span>仓库</span><b>{{selectedEmployee.warehouse_name}}</b></div>
          <div class="employee-summary-stat"><span>范围内作业</span><b>{{fmt(selectedEmployee.scans)}} 件</b></div>
          <div class="employee-summary-stat"><span>正常率</span><b :class="selectedEmployee.normal_rate != null && selectedEmployee.normal_rate < 50 ? 'is-danger' : 'is-primary'">{{selectedEmployee.normal_rate == null ? '—' : selectedEmployee.normal_rate + '%'}}</b></div>
          <div class="employee-summary-stat"><span>趋势</span><el-tag size="small" effect="light" :type="trendType(selectedEmployee.trend)">{{trendLabel(selectedEmployee.trend)}}</el-tag></div>
        </div>
        <section class="employee-trend-card">
          <div class="employee-dialog-heading"><div><b>每日正常率趋势</b><small>所选范围内有数据的完整作业日</small></div><span class="trend-unit">单位：%</span></div>
          <div v-if="trendLoading" class="trend-loading">读取趋势中…</div><div v-else-if="employeeTrend" class="employee-trend"><div class="chart-stage"><div class="chart-y-axis"><span v-for="tick in chartTicks(employeeTrend.series)" :key="tick">{{tick}}%</span></div><svg viewBox="0 0 100 100" preserveAspectRatio="none"><polyline :points="employeeTrendPoints" fill="none" class="chart-line line-0"/></svg></div><div class="chart-x-axis"><span v-for="(row,index) in employeeTrend.series" :key="row.day" :style="{left: (index / Math.max(1, employeeTrend.series.length - 1) * 100) + '%'}">{{row.day.slice(5)}}</span></div><div class="chart-axis-caption">作业日期</div><div class="chart-y-caption">正常率</div></div>
        </section>
        <section class="employee-log-card"><div class="employee-dialog-heading"><div><b>每日作业日志</b><small>按作业日期汇总，便于判断员工变化</small></div></div><div class="employee-log-table-wrap"><table class="employee-log-table"><thead><tr><th>日期</th><th>作业总数</th><th>正常</th><th>偏快</th><th>偏慢</th><th>中断</th><th>正常率</th></tr></thead><tbody><tr v-for="row in employeeTrend?.series || []" :key="row.day"><td>{{row.day}}</td><td>{{fmt(row.scans)}}</td><td class="positive-number">{{fmt(row.normal)}}</td><td>{{fmt(row.fast)}}</td><td>{{fmt(row.slow)}}</td><td>{{fmt(row.interrupted)}}</td><td><b>{{row.normal_rate == null ? '—' : row.normal_rate + '%'}}</b></td></tr><tr v-if="!employeeTrend?.series?.length"><td colspan="7" class="dialog-empty">暂无每日作业日志</td></tr></tbody></table></div></section>
        <section class="employee-detail-card"><div class="employee-dialog-heading"><div><b>逐件明细</b><small>共 {{fmt(employeeDetails.total)}} 条，按正常区间浮动值判定</small></div></div><div class="employee-detail-table-wrap"><table class="employee-detail-table"><thead><tr><th>日期</th><th>扫描时间</th><th>SKU</th><th>SKU中文名</th><th>间隔秒数</th><th>正常区间</th><th>判定</th><th>原因</th></tr></thead><tbody><tr v-for="row in employeeDetails.items" :key="row.day + '-' + row.event_id"><td>{{row.day}}</td><td>{{row.scanned_at}}</td><td><b>{{row.sku}}</b></td><td>{{row.sku_name || '—'}}</td><td>{{row.interval == null ? '—' : row.interval}}</td><td class="normal-range-cell">{{normalRange(row)}}</td><td><el-tag size="small" effect="light" :type="row.status === '正常' ? 'success' : row.status === '偏快' ? 'warning' : 'danger'">{{row.status}}</el-tag></td><td class="reason-cell">{{row.reason || '—'}}</td></tr><tr v-if="!employeeDetails.items.length"><td colspan="8" class="dialog-empty">暂无逐件明细</td></tr></tbody></table></div><el-pagination class="employee-dialog-pagination" small background :current-page="employeeDetailsPage" :page-size="20" :total="employeeDetails.total" layout="total, prev, pager, next" @update:current-page="value => { employeeDetailsPage=value; loadEmployeeDetails() }"/></section>
      </template>
    </el-dialog>
    <el-dialog v-model="selectedAlert" class="alert-details-dialog" title="当天预警明细" width="min(1100px, 96vw)" destroy-on-close><div v-if="selectedAlert" class="dialog-summary"><div><b>{{selectedAlert.employee_name || selectedAlert.employee_id}}</b><span>{{names[selectedAlert.warehouse]}} · 预警日期 {{selectedAlertDay}} · 明细范围 {{selectedStart}} 至 {{selectedEnd}}</span></div><el-tag type="danger">异常率 {{selectedAlert.anomaly_rate}}%</el-tag></div><div v-if="alertDetailsLoading" class="dialog-loading">正在加载明细…</div><template v-else><div class="alert-details-table-wrap"><table class="alert-details-table"><thead><tr><th>扫描时间</th><th>SKU</th><th>SKU中文名</th><th>间隔秒数</th><th>正常区间</th><th>判定</th><th>原因</th></tr></thead><tbody><tr v-for="row in alertDetails.items" :key="row.day + '-' + row.event_id"><td>{{row.scanned_at}}</td><td>{{row.sku}}</td><td>{{row.sku_name || '—'}}</td><td>{{row.interval == null ? '—' : row.interval}}</td><td class="normal-range-cell">{{normalRange(row)}}</td><td><el-tag size="small" :type="row.status === '正常' ? 'success' : row.status === '偏快' ? 'warning' : 'danger'">{{row.status}}</el-tag></td><td>{{row.reason || '—'}}</td></tr><tr v-if="!alertDetails.items.length"><td colspan="7" class="dialog-empty">暂无明细</td></tr></tbody></table></div><el-pagination class="dialog-pagination" small background :current-page="alertDetailsPage" :page-size="20" :total="alertDetails.total" layout="total, prev, pager, next" @update:current-page="value => { alertDetailsPage=value; loadAlertDetails() }"/></template></el-dialog>
    <el-dialog v-model="selectedSku" class="sku-details-dialog" title="款号异常明细" width="min(1180px, 96vw)" destroy-on-close>
      <template v-if="selectedSku">
        <div class="dialog-summary sku-dialog-summary"><div><b>{{selectedSku.sku}}</b><span>{{selectedSku.sku_name || '—'}} · {{selectedSku.warehouse_name}} · {{selectedSku.season || '—'}} · {{selectedSku.method || '—'}}</span></div><el-tag type="danger">异常率 {{selectedSku.anomaly_rate}}%</el-tag></div>
        <div class="sku-detail-range">所选范围 {{skuDetails.start || selectedStart}} 至 {{skuDetails.end || selectedEnd}}，共 {{fmt(skuDetails.total)}} 条逐件记录</div>
        <div v-if="skuDetailsLoading" class="dialog-loading">正在加载明细…</div>
         <template v-else><div class="alert-details-table-wrap sku-details-table-wrap"><table class="alert-details-table"><thead><tr><th>日期</th><th>扫描时间</th><th>员工</th><th>SKU中文名</th><th>间隔秒数</th><th>正常区间</th><th>判定</th><th>原因</th></tr></thead><tbody><tr v-for="row in skuDetails.items" :key="row.day + '-' + row.event_id"><td>{{row.day}}</td><td>{{row.scanned_at}}</td><td><b>{{row.employee_name || row.employee_id}}</b></td><td>{{row.sku_name || selectedSku.sku_name || '—'}}</td><td>{{row.interval == null ? '—' : row.interval}}</td><td class="normal-range-cell">{{normalRange(row)}}</td><td><el-tag size="small" effect="light" :type="row.status === '正常' ? 'success' : row.status === '偏快' ? 'warning' : 'danger'">{{row.status}}</el-tag></td><td>{{row.reason || '—'}}</td></tr><tr v-if="!skuDetails.items.length"><td colspan="8" class="dialog-empty">暂无明细</td></tr></tbody></table></div><el-pagination class="dialog-pagination" small background :current-page="skuDetailsPage" :page-size="20" :total="skuDetails.total" layout="total, prev, pager, next" @update:current-page="value => { skuDetailsPage=value; loadSkuDetails() }"/></template>
      </template>
    </el-dialog>
  </section>
</template>
