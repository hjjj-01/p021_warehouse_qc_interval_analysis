import {createApp, h} from 'vue'
import {
  ElAlert, ElBreadcrumb, ElBreadcrumbItem, ElButton, ElCheckbox, ElCollapse, ElCollapseItem, ElConfigProvider,
  ElDatePicker, ElDescriptions, ElDescriptionsItem, ElDialog, ElDrawer, ElEmpty, ElForm, ElFormItem,
  ElIcon, ElInput, ElInputNumber, ElOption, ElPagination, ElPopover, ElRadioButton,
  ElRadioGroup, ElSelect, ElSkeleton, ElTabPane, ElTabs, ElTag
} from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import 'element-plus/dist/index.css'
import 'vxe-pc-ui/es/ui'
import VxeLoading from 'vxe-pc-ui/es/loading'
import VxeTooltip from 'vxe-pc-ui/es/tooltip'
import 'vxe-pc-ui/lib/ui/style/style.css'
import 'vxe-pc-ui/lib/loading/style/style.css'
import 'vxe-pc-ui/lib/tooltip/style/style.css'
import {VxeUI, VxeTable, VxeColumn, VxeColgroup} from 'vxe-table'
import 'vxe-table/lib/style.css'
import App from './App.vue'
import {vxeTableGlobalConfig} from './tableConfig'
import './style.css'

const app = createApp({render:() => h(ElConfigProvider, {locale:zhCn, zIndex:100000}, () => h(App))})
for (const component of [
  ElAlert, ElBreadcrumb, ElBreadcrumbItem, ElButton, ElCheckbox, ElCollapse, ElCollapseItem, ElDatePicker, ElDescriptions,
  ElDescriptionsItem, ElDialog, ElDrawer, ElEmpty, ElForm, ElFormItem, ElIcon, ElInput, ElInputNumber,
  ElOption, ElPagination, ElPopover, ElRadioButton, ElRadioGroup, ElSelect, ElSkeleton, ElTabPane,
  ElTabs, ElTag
]) app.component(component.name, component)
app.use(VxeLoading).use(VxeTooltip).use(VxeTable).use(VxeColumn).use(VxeColgroup)
VxeUI.setConfig(vxeTableGlobalConfig)
app.mount('#app')
