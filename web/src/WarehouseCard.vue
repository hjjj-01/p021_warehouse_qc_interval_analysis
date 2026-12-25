<script setup>
import {ref} from 'vue'
import {OfficeBuilding} from '@element-plus/icons-vue'
import {fmt, statusLabel} from './api'
defineProps({part:Object, counts:Object, basis:String})
defineEmits(['detail'])
const collapse = ref([])
</script>
<template>
<article class="warehouse-card">
  <div class="warehouse-title"><span><el-icon><OfficeBuilding/></el-icon><strong>{{part.name}}</strong></span>
    <el-tag v-if="part.sync_enabled===false" size="small" type="info" effect="plain">已停止同步</el-tag>
    <el-tag v-else size="small" :type="part.status==='ok'?'success':part.status==='failed'?'danger':'info'" effect="plain">
      {{part.status==='ok'?'已采集':part.status==='failed'?'采集失败':'待采集'}}
    </el-tag>
  </div>
  <div v-if="part.revision" class="warehouse-content">
    <span><b>{{fmt(counts.scans)}}</b> 件扫描</span>
    <el-popover trigger="click" placement="bottom" :width="285">
      <template #reference><el-button link type="primary" size="small">判定分布</el-button></template>
      <strong>{{part.name}} · {{basis==='past'?'作业当时':'当前标准'}}</strong>
      <el-descriptions :column="1" size="small" class="distribution"><el-descriptions-item v-for="(n,s) in counts[basis]" :key="s" :label="statusLabel(s)">{{fmt(n)}}</el-descriptions-item></el-descriptions>
    </el-popover>
    <el-button link type="primary" size="small" @click="$emit('detail')">扫描明细</el-button>
  </div>
  <small v-if="part.revision">成功采集 {{part.published?.replace('T',' ').slice(0,19)}}{{part.status!=='ok'?' · 上次完整批次':''}}</small>
  <small v-else>暂无该日完整批次</small>
  <el-collapse v-if="part.message" v-model="collapse" class="batch-feedback"><el-collapse-item title="查看采集失败原因" name="reason"><p class="failure">{{part.message}}</p></el-collapse-item></el-collapse>
</article>
</template>
