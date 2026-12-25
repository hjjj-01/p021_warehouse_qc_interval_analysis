<script setup>
import {computed, onMounted, ref, watch} from 'vue'
import {Box, List, Operation, Odometer} from '@element-plus/icons-vue'
import {api} from './api'
import Detail from './Detail.vue'
import RuleEditor from './RuleEditor.vue'
import Dashboard from './Dashboard.vue'

const tabs = [
  {key:'dashboard', label:'管理层看板', icon:Odometer},
  {key:'detail', label:'员工明细', icon:List},
  {key:'rules', label:'标准维护', icon:Operation}
]
const tab = ref('dashboard'), context = ref(null), error = ref('')
const detailVisited = ref(false), rulesVisited = ref(false), editor = ref(null)
const dashboardVisited = ref(true)
const drill = ref(null), revision = ref(0)
const title = computed(() => tabs.find(t => t.key === tab.value).label)
watch(tab, value => {
  if (value === 'detail') detailVisited.value = true
  if (value === 'rules') rulesVisited.value = true
  if (value === 'dashboard') dashboardVisited.value = true
}, {flush:'sync'})
async function initialize() {
  error.value = ''
  try { context.value = await api('context') }
  catch (e) { error.value = e.message }
}
function openDetail(scope) {
  drill.value = {...scope}
  tab.value = 'detail'
}
function beforeLeave(to, from) {
  return from === 'rules' && to !== from ? editor.value?.allowLeave() ?? true : true
}
onMounted(initialize)
</script>
<template>
<header class="topbar">
  <div class="brand"><span class="brand-icon"><el-icon :size="21"><Box/></el-icon></span><strong>仓储质检</strong></div>
  <el-tabs v-model="tab" class="main-nav" :before-leave="beforeLeave" aria-label="主导航">
    <el-tab-pane v-for="item in tabs" :key="item.key" :name="item.key">
      <template #label><el-icon><component :is="item.icon"/></el-icon><span>{{item.label}}</span></template>
    </el-tab-pane>
  </el-tabs>
</header>
<main class="workspace">
  <div class="page-title"><div><el-breadcrumb separator="/"><el-breadcrumb-item>仓储运营</el-breadcrumb-item><el-breadcrumb-item>质检作业分析</el-breadcrumb-item></el-breadcrumb><h1>{{title}}</h1></div></div>
  <el-alert v-if="error" type="error" show-icon :closable="false" :title="error"><el-button link type="primary" @click="initialize">重新加载</el-button></el-alert>
  <template v-if="context">
    <Dashboard v-if="dashboardVisited" v-show="tab==='dashboard'" :context="context" :active="tab==='dashboard'" :revision="revision" @detail="openDetail"/>
    <Detail v-if="detailVisited" v-show="tab==='detail'" :context="context" :active="tab==='detail'" :revision="revision" :drill="drill"/>
    <RuleEditor v-if="rulesVisited" v-show="tab==='rules'" ref="editor" @saved="revision++"/>
  </template>
  <el-skeleton v-else-if="!error" animated :rows="5"/>
</main>
</template>
