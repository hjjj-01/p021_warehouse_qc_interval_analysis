export async function api(path, params = {}, init = {}) {
  const url = new URL('api/' + path, document.baseURI)
  for (const [key, value] of Object.entries(params)) {
    if (value !== '' && value != null) url.searchParams.set(key, value)
  }
  const response = await fetch(url, {cache:'no-store', ...init})
  if (!response.ok) {
    const problem = await response.json().catch(() => ({}))
    const error = new Error(typeof problem.detail === 'string' ? problem.detail : '请求失败，请检查输入或重试。')
    error.status = response.status
    throw error
  }
  return response.json()
}
export const names = {haochun:'好春仓'}
export const whKeys = Object.keys(names)
export const statusLabel = status => status === '同刻顺序待核实' ? '扫码时间相同' : status
export const fmt = value => value == null ? '—' : Number(value).toLocaleString('zh-CN', {maximumFractionDigits:10})
export const clock = time => time ? time.split('T')[1].replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '') : '—'
export const judged = counts => counts['正常'] + counts['偏快'] + counts['偏慢']
