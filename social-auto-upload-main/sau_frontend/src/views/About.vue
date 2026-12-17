<template>
  <section class="about">
    <header class="about-heading">
      <div class="product-mark" aria-hidden="true">云</div>
      <div>
        <h2>云策</h2>
        <p>在一个工作区完成内容、审核、发布和回复。</p>
      </div>
    </header>

    <dl class="about-facts">
      <div>
        <dt>支持平台</dt>
        <dd class="platform-list">
          <span v-for="name in platforms" :key="name" class="platform-chip">{{ name }}</span>
        </dd>
      </div>
      <div>
        <dt>数据位置</dt>
        <dd>账号、素材与运营记录保存在当前部署环境，便于自行备份和迁移。</dd>
      </div>
      <div>
        <dt>版本</dt>
        <dd>2.0</dd>
      </div>
    </dl>
  </section>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { http } from '@/utils/request'
import { normalizePlatformCatalog } from '@/utils/platformCatalog'

const fallbackPlatforms = [
  '小红书', '视频号', '抖音', '快手', '微博', '百家号', '虎扑', 'YouTube', 'TikTok', '支付宝生活号'
]
const platforms = ref(fallbackPlatforms)

onMounted(async () => {
  try {
    const response = await http.get('/api/v2/platforms', null, { silent: true, timeout: 8000 })
    const names = normalizePlatformCatalog(response.data?.items).map(item => item.name)
    if (names.length) platforms.value = names
  } catch {
    // 保留内置平台清单，关于页不因平台接口暂时不可用而空白
  }
})
</script>

<style scoped lang="scss">
@use '@/styles/variables.scss' as *;

.about { max-width: 680px; padding: 28px; border: 1px solid $border-lighter; border-radius: 16px; background: $paper; }
.about-heading { display: flex; align-items: flex-start; gap: 16px; }
.product-mark { display: grid; place-items: center; flex: none; width: 44px; height: 44px; color: #fffaf5; border-radius: 10px; background: $primary-color; font-size: 18px; }
.about-heading h2 { color: $text-primary; font-size: 20px; font-weight: 500; }
.about-heading p { margin-top: 6px; color: $text-secondary; font-size: 13px; line-height: 1.65; }
.about-facts { display: grid; gap: 0; margin-top: 28px; border-top: 1px solid $border-lighter; }
.about-facts div { display: grid; grid-template-columns: 72px minmax(0, 1fr); gap: 16px; padding: 14px 0; border-bottom: 1px solid $border-lighter; }
.about-facts dt { color: $text-placeholder; font-size: 12px; }
.about-facts dd { color: $text-regular; font-size: 13px; line-height: 1.6; }
.platform-list { display: flex; flex-wrap: wrap; gap: 6px; }
.platform-chip { padding: 2px 8px; color: $text-regular; border: 1px solid $border-light; border-radius: 999px; background: $bg-color-raised; font-size: 12px; }
@media (max-width: 720px) { .about { padding: 20px; } }
</style>
