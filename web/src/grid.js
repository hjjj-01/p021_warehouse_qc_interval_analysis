import {nextTick, onBeforeUnmount, onMounted, ref} from 'vue'

export function useTableSize() {
  const host = ref(null)
  const grid = ref(null)
  let observer, frame
  onMounted(() => {
    observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(async () => {
        await nextTick()
        if (host.value?.clientHeight) grid.value?.recalculate(true)
      })
    })
    observer.observe(host.value)
  })
  onBeforeUnmount(() => {observer?.disconnect(); cancelAnimationFrame(frame)})
  return {host, grid}
}
export const pageSizes = [10, 15, 20, 50, 100]
