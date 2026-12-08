<template>
  <div class="publish-records">
    <el-alert
      v-if="hasNoAccounts"
      title="当前没有登录账号，无法查看发布数据"
      description="请先到「账号管理」添加并登录账号，发布数据同步后即可在这里查看。"
      type="info"
      show-icon
      :closable="false"
      style="margin-bottom: 14px;"
    />
    <el-alert v-if="expiredAccounts.length" type="warning" :closable="false" class="account-alert">
      <template #title>
        <span>以下账号登录已过期，请到「账号管理」重新扫码：{{ expiredAccounts.join('、') }}</span>
      </template>
    </el-alert>

    <div class="toolbar">
      <el-radio-group v-model="view">
        <el-radio-button label="overview">数据看板</el-radio-button>
        <el-radio-button label="records">发布记录</el-radio-button>
        <el-radio-button label="jobs">任务队列</el-radio-button>
        <el-radio-button label="unmatched">待关联</el-radio-button>
      </el-radio-group>
      <div class="toolbar-actions">
        <el-tag size="small" :type="notify.configured ? 'success' : 'info'">{{ notify.configured ? '异常通知已配置' : '未配置异常通知' }}</el-tag>
        <el-button v-if="notify.configured" size="small" @click="testNotify">测试通知</el-button>
        <span v-if="lastFetchedAt" class="sync-time">上次同步 {{ formatTime(lastFetchedAt) }}</span>
        <el-button size="small" @click="triggerPatrol" :loading="patrolling">检查账号</el-button>
        <el-button size="small" @click="loadAll">刷新</el-button>
        <el-button size="small" type="primary" @click="triggerSync" :loading="syncing">
          {{ syncing ? '正在同步数据' : '立即同步数据' }}
        </el-button>
      </div>
    </div>

    <el-card
      v-if="view === 'overview' || view === 'records'"
      shadow="never"
      class="filter-card"
    >
      <div class="filter-heading">
        <div>
          <strong>筛选与排序</strong>
          <span>按作品发布时间、平台和账号独立查看数据</span>
        </div>
        <span class="filter-count">当前筛选 {{ filteredContents }} 条作品</span>
      </div>
      <el-form class="filter-form" inline @submit.prevent="applyFilters">
        <el-form-item label="平台">
          <el-select
            v-model="filterDraft.platform"
            clearable
            placeholder="全部平台"
            style="width: 132px"
            @change="handlePlatformChange"
          >
            <el-option
              v-for="item in availablePlatforms"
              :key="item.value"
              :label="item.label"
              :value="item.value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="账号">
          <el-select
            v-model="filterDraft.accountKey"
            clearable
            filterable
            placeholder="全部账号"
            style="width: 210px"
          >
            <el-option
              v-for="item in availableAccountOptions"
              :key="item.value"
              :label="item.label"
              :value="item.value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="发布时间">
          <el-date-picker
            v-model="filterDraft.dateRange"
            type="daterange"
            value-format="YYYY-MM-DD"
            range-separator="至"
            start-placeholder="开始日期"
            end-placeholder="结束日期"
            :shortcuts="dateShortcuts"
            style="width: 260px"
          />
        </el-form-item>
        <el-form-item label="播放量">
          <div class="play-range">
            <el-input-number
              v-model="filterDraft.minPlays"
              :min="0"
              :controls="false"
              placeholder="最低"
            />
            <span>至</span>
            <el-input-number
              v-model="filterDraft.maxPlays"
              :min="0"
              :controls="false"
              placeholder="最高"
            />
          </div>
        </el-form-item>
        <el-form-item label="排序">
          <div class="sort-controls">
            <el-select v-model="filterDraft.sortBy" style="width: 116px">
              <el-option
                v-for="item in sortOptions"
                :key="item.value"
                :label="item.label"
                :value="item.value"
              />
            </el-select>
            <el-select v-model="filterDraft.sortOrder" style="width: 88px">
              <el-option label="降序" value="desc" />
              <el-option label="升序" value="asc" />
            </el-select>
          </div>
        </el-form-item>
        <el-form-item class="filter-actions">
          <el-button type="primary" @click="applyFilters">查询</el-button>
          <el-button @click="resetFilters">重置</el-button>
        </el-form-item>
      </el-form>
      <div class="filter-context">
        <el-tag effect="plain" type="info">{{ filterContextText }}</el-tag>
        <span v-if="summary.undated_contents">
          {{ summary.undated_contents }} 条作品缺少可识别的发布时间，未计入时间筛选
        </span>
      </div>
    </el-card>

    <template v-if="view === 'overview'">
      <div class="metric-grid">
        <div class="metric-card">
          <span class="metric-label">总播放量</span>
          <strong>{{ formatNum(totals.plays) }}</strong>
          <small>{{ contentCount }} 条已回填作品</small>
        </div>
        <div class="metric-card">
          <span class="metric-label">总点赞</span>
          <strong>{{ formatNum(totals.likes) }}</strong>
          <small>互动率 {{ engagementRate }}%</small>
        </div>
        <div class="metric-card">
          <span class="metric-label">总评论</span>
          <strong>{{ formatNum(totals.comments) }}</strong>
          <small>收藏 {{ formatNum(totals.collects) }}</small>
        </div>
        <div class="metric-card">
          <span class="metric-label">涨粉</span>
          <strong>{{ formatNum(totals.followers) }}</strong>
          <small>按平台后台统计</small>
        </div>
      </div>

      <el-row :gutter="16">
        <el-col :xs="24" :lg="11">
          <el-card shadow="never" class="panel-card">
            <template #header><span>平台表现</span></template>
            <el-table :data="summary.platform_totals" size="small" stripe>
              <el-table-column label="平台" width="90">
                <template #default="s">
                  <el-tag size="small" :type="platformTag(s.row.platform)">{{ platformName(s.row.platform) }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column prop="contents" label="作品" width="64" />
              <el-table-column label="播放" min-width="90">
                <template #default="s">{{ formatNum(s.row.plays) }}</template>
              </el-table-column>
              <el-table-column label="点赞" min-width="70">
                <template #default="s">{{ formatNum(s.row.likes) }}</template>
              </el-table-column>
              <el-table-column label="涨粉" width="70">
                <template #default="s">{{ formatNum(s.row.followers) }}</template>
              </el-table-column>
            </el-table>
          </el-card>
        </el-col>
        <el-col :xs="24" :lg="13">
          <el-card shadow="never" class="panel-card">
            <template #header><span>账号表现</span></template>
            <el-table :data="summary.account_totals" size="small" stripe>
              <el-table-column prop="account" label="账号" min-width="110" show-overflow-tooltip />
              <el-table-column label="平台" width="86">
                <template #default="s">{{ s.row.name }}</template>
              </el-table-column>
              <el-table-column label="播放" min-width="90">
                <template #default="s">{{ formatNum(s.row.plays) }}</template>
              </el-table-column>
              <el-table-column label="互动" min-width="80">
                <template #default="s">{{ formatNum(s.row.likes + s.row.comments + s.row.collects) }}</template>
              </el-table-column>
              <el-table-column label="涨粉" width="70">
                <template #default="s">{{ formatNum(s.row.followers) }}</template>
              </el-table-column>
            </el-table>
          </el-card>
        </el-col>
      </el-row>

      <el-card shadow="never" class="panel-card">
        <template #header>
          <div class="section-heading">
            <span>内容话题表现</span>
            <span class="section-context">{{ topicTotals.length }} 个话题 · {{ filterContextText }}</span>
          </div>
        </template>
        <el-table v-if="topicTotals.length" :data="topicTotals" size="small" stripe max-height="640">
          <el-table-column label="归属账号" min-width="145">
            <template #default="s">
              <strong class="account-name">{{ s.row.account }}</strong>
              <el-tag size="small" :type="platformTag(s.row.platform)" class="platform-tag">
                {{ s.row.name || platformName(s.row.platform) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="话题" min-width="150">
            <template #default="s"><el-tag size="small" effect="plain">#{{ s.row.topic }}</el-tag></template>
          </el-table-column>
          <el-table-column prop="contents" label="作品" width="70" />
          <el-table-column label="平均播放" width="100">
            <template #default="s"><span class="strong-num">{{ formatNum(s.row.avg_plays) }}</span></template>
          </el-table-column>
          <el-table-column label="总播放" width="100">
            <template #default="s">{{ formatNum(s.row.plays) }}</template>
          </el-table-column>
          <el-table-column label="点赞" width="80">
            <template #default="s">{{ formatNum(s.row.likes) }}</template>
          </el-table-column>
          <el-table-column label="收藏" width="80">
            <template #default="s">{{ formatNum(s.row.collects) }}</template>
          </el-table-column>
          <el-table-column label="涨粉" width="80">
            <template #default="s">{{ formatNum(s.row.followers) }}</template>
          </el-table-column>
        </el-table>
        <el-empty
          v-else
          :image-size="64"
        >
          <template #description>
            <div>当前筛选条件下没有可识别的话题</div>
            <small class="topic-empty-hint">
              话题从作品标题和正文中的 # 标签识别。
            </small>
          </template>
        </el-empty>
      </el-card>

      <el-row :gutter="12" class="panel-row">
        <el-col :span="14">
          <el-card shadow="never" class="panel-card">
            <template #header>
              <span>月度趋势</span>
              <el-button size="small" text @click="loadTrend">刷新</el-button>
            </template>
            <el-table :data="trend.series || []" size="small" stripe>
              <el-table-column prop="month" label="月份" width="88" />
              <el-table-column prop="jobs" label="发布" width="66" />
              <el-table-column prop="success" label="成功" width="66" />
              <el-table-column label="播放" min-width="90">
                <template #default="s">{{ formatNum(s.row.plays) }}</template>
              </el-table-column>
              <el-table-column label="环比" width="86">
                <template #default="s">
                  <span v-if="s.row.plays_growth === null || s.row.plays_growth === undefined" class="muted-action">—</span>
                  <span v-else :class="s.row.plays_growth >= 0 ? 'growth-up' : 'growth-down'">
                    {{ s.row.plays_growth >= 0 ? '+' : '' }}{{ s.row.plays_growth }}%
                  </span>
                </template>
              </el-table-column>
              <el-table-column label="点赞" width="80">
                <template #default="s">{{ formatNum(s.row.likes) }}</template>
              </el-table-column>
              <el-table-column label="评论" width="80">
                <template #default="s">{{ formatNum(s.row.comments) }}</template>
              </el-table-column>
            </el-table>
            <el-empty v-if="!(trend.series || []).length" description="暂无趋势数据" :image-size="60" />
          </el-card>
        </el-col>
        <el-col :span="10">
          <el-card shadow="never" class="panel-card">
            <template #header>
              <span>成交漏斗</span>
              <el-button size="small" text @click="loadFunnel">刷新</el-button>
            </template>
            <div v-for="stage in (funnel.stages || [])" :key="stage.stage" class="funnel-stage">
              <span class="funnel-name">{{ stage.name }}</span>
              <span class="funnel-count">{{ stage.count }}</span>
              <span class="funnel-rate">{{ stage.rate }}%</span>
            </div>
            <el-empty v-if="!(funnel.stages || []).length" description="暂无漏斗数据" :image-size="60" />
            <div v-if="funnel.inbound_messages !== undefined" class="funnel-hint">
              口径说明：以上按「客户数」统计，窗口内收到私信
              {{ funnel.inbound_messages }} 条、发出回复 {{ funnel.outbound_messages }} 条。
            </div>
            <div v-if="completion.estimated" class="funnel-hint">
              估算完播指标：{{ completion.estimated_completion }}（非平台真实完播率）
            </div>
          </el-card>
        </el-col>
      </el-row>

      <el-card shadow="never" class="panel-card top-card">
        <template #header>
          <div class="section-heading">
            <span>作品表现</span>
            <span class="section-context">{{ filteredContents }} 条 · 按{{ sortFieldLabel(summary.filters?.sort_by) }}{{ summary.filters?.sort_order === 'asc' ? '升序' : '降序' }}</span>
          </div>
        </template>
        <el-table v-if="summary.top_contents?.length" :data="summary.top_contents" size="small" stripe>
          <el-table-column type="index" label="#" width="52" />
          <el-table-column label="平台" width="84">
            <template #default="s"><el-tag size="small" :type="platformTag(s.row.platform)">{{ platformName(s.row.platform) }}</el-tag></template>
          </el-table-column>
          <el-table-column prop="title" label="作品" min-width="220" show-overflow-tooltip />
          <el-table-column label="话题" min-width="150">
            <template #default="s">
              <el-tag v-for="topic in (s.row.topics || []).slice(0, 2)" :key="topic" size="small" effect="plain" class="topic-tag">#{{ topic }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="account" label="账号" width="100" show-overflow-tooltip />
          <el-table-column label="播放" width="88">
            <template #default="s"><span class="strong-num">{{ formatNum(s.row.plays) }}</span></template>
          </el-table-column>
          <el-table-column label="点赞" width="68">
            <template #default="s">{{ formatNum(s.row.likes) }}</template>
          </el-table-column>
          <el-table-column label="收藏" width="68">
            <template #default="s">{{ formatNum(s.row.collects) }}</template>
          </el-table-column>
          <el-table-column prop="published_at" label="发布时间" width="150" />
        </el-table>
        <el-empty v-else description="当前筛选条件下没有作品数据" :image-size="70" />
      </el-card>
    </template>

    <el-table v-if="view === 'records'" :data="records" border stripe size="small">
      <el-table-column type="expand">
        <template #default="s">
          <div class="expand-stats">
            <el-empty v-if="!s.row.stats?.length" description="尚未匹配到平台数据" :image-size="50" />
            <el-table v-else :data="s.row.stats" size="small" border>
              <el-table-column prop="title" label="平台作品" min-width="220" show-overflow-tooltip />
              <el-table-column label="播放" width="90"><template #default="d">{{ formatNum(d.row.plays) }}</template></el-table-column>
              <el-table-column label="点赞" width="76"><template #default="d">{{ formatNum(d.row.likes) }}</template></el-table-column>
              <el-table-column label="评论" width="76"><template #default="d">{{ formatNum(d.row.comments) }}</template></el-table-column>
              <el-table-column label="收藏" width="76"><template #default="d">{{ formatNum(d.row.collects) }}</template></el-table-column>
              <el-table-column label="分享" width="76"><template #default="d">{{ formatNum(d.row.shares) }}</template></el-table-column>
              <el-table-column label="涨粉" width="76"><template #default="d">{{ formatNum(d.row.followers) }}</template></el-table-column>
              <el-table-column prop="fetched_at" label="同步时间" width="150" />
            </el-table>
          </div>
        </template>
      </el-table-column>
      <el-table-column prop="id" label="#" width="58" />
      <el-table-column prop="created_at" label="时间" width="152" />
      <el-table-column label="平台" width="84">
        <template #default="s"><el-tag size="small" :type="platformTag(s.row.type)">{{ platformName(s.row.type) }}</el-tag></template>
      </el-table-column>
      <el-table-column prop="title" label="标题" min-width="170" show-overflow-tooltip />
      <el-table-column label="账号" min-width="100" show-overflow-tooltip>
        <template #default="s">{{ (s.row.account_names || []).join('、') || s.row.accounts }}</template>
      </el-table-column>
      <el-table-column label="播放" width="86" align="right">
        <template #default="s">{{ s.row.stats_summary?.plays ? formatNum(s.row.stats_summary.plays) : '—' }}</template>
      </el-table-column>
      <el-table-column label="点赞" width="72" align="right">
        <template #default="s">{{ s.row.stats_summary?.likes ? formatNum(s.row.stats_summary.likes) : '—' }}</template>
      </el-table-column>
      <el-table-column label="评论" width="72" align="right">
        <template #default="s">{{ s.row.stats_summary?.comments ? formatNum(s.row.stats_summary.comments) : '—' }}</template>
      </el-table-column>
      <el-table-column label="涨粉" width="72" align="right">
        <template #default="s">{{ s.row.stats_summary?.followers ? formatNum(s.row.stats_summary.followers) : '—' }}</template>
      </el-table-column>
      <el-table-column label="结果" width="84">
        <template #default="s">
          <el-tag size="small" :type="jobTagType(s.row.status)">
            {{ recordStatusText(s.row.status) }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="error" label="失败原因" min-width="160" show-overflow-tooltip />
    </el-table>

    <div v-if="view === 'jobs' && selectedJobIds.length" class="job-bulk-bar">
      <span>已选择 <strong>{{ selectedJobIds.length }}</strong> 个任务</span>
      <el-button size="small" @click="batchJobAction('retry')">批量重试失败项</el-button>
      <el-button size="small" type="warning" @click="batchJobAction('cancel')">批量取消</el-button>
      <el-button size="small" @click="batchJobAction('drafts')">批量发布草稿</el-button>
      <el-button size="small" text @click="clearJobSelection">取消选择</el-button>
    </div>
    <el-table v-if="view === 'jobs'" ref="jobTable" :data="jobs" row-key="id" border stripe size="small" @expand-change="onExpandJob" @selection-change="handleJobSelection">
      <el-table-column type="selection" width="42" />
      <el-table-column type="expand">
        <template #default="s">
          <div class="job-items">
            <div v-if="itemsLoading[s.row.id]" class="job-items-hint">正在加载子任务…</div>
            <template v-else>
              <div v-if="jobProgress[s.row.id]" class="job-items-hint">
                进度 {{ jobProgress[s.row.id].percent }}% ·
                成功 {{ jobProgress[s.row.id].success }} / 处理中 {{ jobProgress[s.row.id].processing || 0 }} /
                定时 {{ jobProgress[s.row.id].scheduled || 0 }} / 失败 {{ jobProgress[s.row.id].failed }} / 跳过 {{ jobProgress[s.row.id].skipped }}
                <span v-if="jobProgress[s.row.id].draft"> / 草稿 {{ jobProgress[s.row.id].draft }}</span>
              </div>
              <el-table v-if="(jobItems[s.row.id] || []).length" :data="jobItems[s.row.id]" size="small" border>
                <el-table-column prop="file" label="素材" min-width="150" show-overflow-tooltip />
                <el-table-column prop="account_name" label="账号" width="120" show-overflow-tooltip />
                <el-table-column label="状态" width="88">
                  <template #default="it">
                    <el-tag size="small" :type="itemTagType(it.row.status)">{{ itemStatusText(it.row.status) }}</el-tag>
                  </template>
                </el-table-column>
                <el-table-column label="平台阶段" width="106">
                  <template #default="it">
                    {{ publishStageText(it.row.publish_stage, it.row.stage_status) }}
                  </template>
                </el-table-column>
                <el-table-column label="可见性" width="90">
                  <template #default="it">
                    <el-tag size="small" :type="it.row.visibility === 'draft' ? 'info' : 'success'">
                      {{ visibilityText(it.row.visibility) }}
                    </el-tag>
                  </template>
                </el-table-column>
                <el-table-column label="内容形态" width="86">
                  <template #default="it">
                    {{ it.row.content_type === 'image-text' ? '图文' : '视频' }}
                  </template>
                </el-table-column>
                <el-table-column prop="attempts" label="尝试" width="60" />
                <el-table-column prop="remote_status" label="平台状态" width="96">
                  <template #default="it">{{ postStateText(it.row.remote_status) }}</template>
                </el-table-column>
                <el-table-column prop="remote_id" label="作品 ID" width="150" show-overflow-tooltip />
                <el-table-column label="作品链接" width="96">
                  <template #default="it">
                    <a
                      v-if="it.row.publishUrl"
                      class="publish-link"
                      :href="it.row.publishUrl"
                      target="_blank"
                      rel="noopener noreferrer"
                    >打开作品</a>
                    <span v-else class="muted-action">—</span>
                  </template>
                </el-table-column>
                <el-table-column label="作品操作" width="176" fixed="right">
                  <template #default="it">
                    <template v-if="it.row.remote_id && it.row.status === 'success' && canManageWorks(s.row)">
                      <el-tag v-if="it.row.remote_delete_status === 'success'" size="small" type="info">已删除</el-tag>
                      <template v-else>
                        <el-button size="small" type="danger" plain @click="deleteRemotePost(s.row, it.row)">删除平台作品</el-button>
                        <el-button size="small" type="primary" plain @click="openReplacement(s.row, it.row)">更正并替换</el-button>
                      </template>
                      <div v-if="it.row.remote_delete_status === 'failed'" class="delete-error">
                        {{ it.row.remote_delete_error || '上次删除失败' }}
                      </div>
                    </template>
                    <span v-else class="muted-action">—</span>
                  </template>
                </el-table-column>
                <el-table-column prop="error" label="原因" min-width="220" show-overflow-tooltip />
              </el-table>
              <div v-else class="job-items-hint">暂无子任务（旧任务未展开，或任务还在排队）</div>
            </template>
          </div>
        </template>
      </el-table-column>
      <el-table-column prop="id" label="#" width="58" />
      <el-table-column prop="created_at" label="入队时间" width="152" />
      <el-table-column label="平台" width="84">
        <template #default="s"><el-tag size="small" :type="platformTag(s.row.type)">{{ platformName(s.row.type) }}</el-tag></template>
      </el-table-column>
      <el-table-column prop="title" label="标题" min-width="170" show-overflow-tooltip />
      <el-table-column label="状态" width="92">
        <template #default="s">
          <el-tag size="small" :type="jobTagType(s.row.status)">
            {{ jobStatusText(s.row) }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="retry_count" label="重试" width="58" />
      <el-table-column prop="result" label="结果/原因" min-width="190" show-overflow-tooltip />
      <el-table-column label="操作" width="130">
        <template #default="s">
          <el-button
            v-if="['pending','running','pending_review','scheduled'].includes(s.row.status)"
            size="small" type="warning" @click="cancelJob(s.row)"
          >取消</el-button>
          <el-button
            v-else-if="['failed','partial_success'].includes(s.row.status)"
            size="small" type="primary" @click="retryFailedJob(s.row)"
          >重试失败项</el-button>
          <el-button
            v-if="s.row.status === 'draft'"
            size="small" type="primary" @click="publishDrafts(s.row)"
          >草稿转发布</el-button>
        </template>
      </el-table-column>
      <el-table-column prop="finished_at" label="完成时间" width="152" />
    </el-table>
    <el-pagination
      v-if="view === 'jobs' && jobPagination.total > jobPagination.page_size"
      v-model:current-page="jobPage"
      :page-size="jobPagination.page_size || 50"
      :total="jobPagination.total"
      layout="prev, pager, next, total"
      class="job-pagination"
      @current-change="loadAll"
    />

    <template v-if="view === 'unmatched'">
      <el-alert type="info" :closable="false" class="account-alert"
        title="这些作品已从平台后台抓取，但未能自动匹配到发布记录。可手动选择对应的发布记录进行关联。" />
      <el-table :data="unmatched" border stripe size="small">
        <el-table-column prop="title" label="作品标题" min-width="200" show-overflow-tooltip />
        <el-table-column label="平台" width="86">
          <template #default="s"><el-tag size="small" :type="platformTag(s.row.platform)">{{ platformName(s.row.platform) }}</el-tag></template>
        </el-table-column>
        <el-table-column prop="account" label="账号" width="110" show-overflow-tooltip />
        <el-table-column label="播放" width="80"><template #default="s">{{ formatNum(s.row.plays) }}</template></el-table-column>
        <el-table-column label="点赞" width="80"><template #default="s">{{ formatNum(s.row.likes) }}</template></el-table-column>
        <el-table-column prop="fetched_at" label="抓取时间" width="150" />
        <el-table-column label="操作" width="90">
          <template #default="s">
            <el-button size="small" type="primary" @click="openLink(s.row)">关联</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!unmatched.length" description="没有待关联的作品" :image-size="70" />
    </template>

    <el-dialog v-model="linkDialog" title="关联到发布记录" width="460px">
      <p class="link-hint">{{ linkStats?.title }}</p>
      <el-select v-model="linkRecordId" placeholder="选择发布记录" style="width:100%">
        <el-option v-for="r in records" :key="r.id" :label="'#' + r.id + ' ' + r.title" :value="r.id" />
      </el-select>
      <el-empty v-if="!records.length" description="暂无发布记录可关联" :image-size="60" />
      <template #footer>
        <el-button @click="linkDialog = false">取消</el-button>
        <el-button type="primary" :disabled="!linkRecordId" @click="linkContent">确认关联</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="replaceDialog" title="更正并替换视频号作品" width="560px" :close-on-click-modal="false">
      <el-alert
        type="warning" :closable="false" show-icon
        title="新作品发布并回查成功后，系统才会删除旧作品；新作品失败时旧作品保持不变。"
        style="margin-bottom:14px"
      />
      <el-form label-width="76px">
        <el-form-item label="原作品">
          <span class="replace-source">{{ replaceItem?.remote_id }}</span>
        </el-form-item>
        <el-form-item label="标题" required>
          <el-input v-model="replaceForm.title" maxlength="30" show-word-limit />
        </el-form-item>
        <el-form-item label="话题">
          <el-input v-model="replaceForm.tags" placeholder="多个话题用逗号分隔，最多 8 个" />
        </el-form-item>
        <el-form-item label="正文">
          <el-input v-model="replaceForm.desc" type="textarea" :rows="5" maxlength="1000" show-word-limit />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="replaceDialog = false">取消</el-button>
        <el-button type="primary" :loading="replaceSubmitting" @click="submitReplacement">加入替换队列</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
defineProps({ embedded: Boolean })
import { ref, computed, onActivated, onDeactivated, onMounted, onUnmounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { http } from '@/utils/request'
import { useAccountStore } from '@/stores/account'
import { useLivePolling } from '@/composables/useLivePolling'

const view = ref('overview')
const accountStore = useAccountStore()
const hasNoAccounts = computed(() => !accountStore.accounts.length)
const jobs = ref([])
const jobTable = ref(null)
const selectedJobIds = ref([])
const jobPage = ref(1)
const jobPagination = ref({ page: 1, page_size: 50, total: 0, pages: 0, has_next: false })
const unmatched = ref([])
const linkDialog = ref(false)
const linkStats = ref(null)
const linkRecordId = ref(null)
const replaceDialog = ref(false)
const replaceItem = ref(null)
const replaceSourceJob = ref(null)
const replaceSubmitting = ref(false)
const replaceForm = ref({ title: '', tags: '', desc: '' })
const notify = ref({ configured: false, type: 'auto' })
const accountStatus = ref([])
const patrolling = ref(false)
const summary = ref({
  records: [],
  platform_totals: [],
  account_totals: [],
  top_contents: [],
  topic_totals: [],
  last_fetched_at: null,
  sync: {},
  filters: {},
  filtered_contents: 0,
  undated_contents: 0,
})
const sortOptions = [
  { value: 'published_at', label: '发布时间' },
  { value: 'avg_plays', label: '平均播放' },
  { value: 'plays', label: '总播放' },
  { value: 'likes', label: '点赞' },
  { value: 'comments', label: '评论' },
  { value: 'collects', label: '收藏' },
  { value: 'followers', label: '涨粉' },
  { value: 'contents', label: '作品数' },
]

function createFilterDraft() {
  return {
    platform: null,
    accountKey: '',
    dateRange: [],
    minPlays: null,
    maxPlays: null,
    sortBy: 'avg_plays',
    sortOrder: 'desc',
  }
}

function dateRangeForDays(days) {
  const end = new Date()
  const start = new Date()
  start.setDate(start.getDate() - days + 1)
  return [start, end]
}

const filterDraft = ref(createFilterDraft())
const dateShortcuts = [
  { text: '近 7 天', value: () => dateRangeForDays(7) },
  { text: '近 30 天', value: () => dateRangeForDays(30) },
  { text: '近 90 天', value: () => dateRangeForDays(90) },
]

// 月度趋势与成交漏斗。
const trend = ref({ months: 6, series: [] })
const funnel = ref({ days: 30, stages: [], inbound_messages: 0, outbound_messages: 0 })
const completion = ref({ estimated: false, estimated_completion: 0 })
let syncPollTimer = null

async function loadTrend() {
  try {
    const res = await http.get('/stats/trend', { months: 6 })
    trend.value = res.data || { months: 6, series: [] }
  } catch (error) {
    console.warn('加载月度趋势失败:', error)
  }
}

async function loadFunnel() {
  try {
    const [funnelRes, completionRes] = await Promise.all([
      http.get('/stats/funnel', { days: 30 }),
      http.get('/stats/completion', { days: 30 }),
    ])
    funnel.value = funnelRes.data || { days: 30, stages: [], inbound_messages: 0, outbound_messages: 0 }
    completion.value = completionRes.data || { estimated: false }
  } catch (error) {
    console.warn('加载成交漏斗失败:', error)
  }
}

const platformNames = {1:'小红书',2:'视频号',3:'抖音',4:'快手',5:'微博',6:'百家号',7:'虎扑',8:'YouTube',9:'TikTok',10:'支付宝生活号'}
const platformTags = {1:'info',2:'warning',3:'danger',4:'success',5:'danger',6:'primary',7:'warning',8:'danger',9:'info',10:'success'}
const platformName = t => platformNames[t] || ('类型' + t)
const platformTag = t => platformTags[t] || 'info'
const records = computed(() => summary.value.records || [])
const topicTotals = computed(() => summary.value.topic_totals || [])
const contentCount = computed(() => (summary.value.platform_totals || []).reduce((sum, p) => sum + Number(p.contents || 0), 0))
const filteredContents = computed(() => Number(summary.value.filtered_contents ?? contentCount.value))
const syncing = computed(() => Boolean(summary.value.sync?.running))
const lastFetchedAt = computed(() => summary.value.last_fetched_at)
const expiredAccounts = computed(() => accountStatus.value.filter(a => !a.alive).map(a => a.account_name || ('账号#' + a.account_id)))
const totals = computed(() => (summary.value.platform_totals || []).reduce((acc, p) => {
  for (const key of ['plays', 'likes', 'comments', 'collects', 'shares', 'followers']) acc[key] += Number(p[key] || 0)
  return acc
}, {plays:0, likes:0, comments:0, collects:0, shares:0, followers:0}))
const engagementRate = computed(() => {
  if (!totals.value.plays) return '0.0'
  return (((totals.value.likes + totals.value.comments + totals.value.collects) / totals.value.plays) * 100).toFixed(1)
})

const availablePlatforms = computed(() => {
  const values = new Map()
  const add = (type, label = '') => {
    const platform = Number(type)
    if (!platform || values.has(platform)) return
    values.set(platform, { value: platform, label: label || platformName(platform) })
  }
  accountStore.accounts.forEach(item => add(item.type, item.platform))
  ;(summary.value.account_totals || []).forEach(item => add(item.platform, item.name))
  return [...values.values()].sort((a, b) => a.value - b.value)
})

const availableAccountOptions = computed(() => {
  const platform = Number(filterDraft.value.platform || 0)
  const values = new Map()
  const add = (type, name) => {
    const platformId = Number(type)
    const accountName = String(name || '').trim()
    if (!platformId || !accountName || (platform && platformId !== platform)) return
    const value = `${platformId}::${accountName}`
    if (!values.has(value)) {
      values.set(value, {
        value,
        type: platformId,
        name: accountName,
        label: `${accountName} · ${platformName(platformId)}`,
      })
    }
  }
  accountStore.accounts.forEach(item => add(item.type, item.name))
  ;(summary.value.account_totals || []).forEach(item => add(item.platform, item.account))
  return [...values.values()].sort((a, b) => a.label.localeCompare(b.label, 'zh-CN'))
})

function selectedAccountOption() {
  return availableAccountOptions.value.find(
    item => item.value === filterDraft.value.accountKey,
  )
}

function handlePlatformChange() {
  const account = selectedAccountOption()
  const platform = Number(filterDraft.value.platform || 0)
  if (account && platform && account.type !== platform) {
    filterDraft.value.accountKey = ''
  }
}

function sortFieldLabel(value) {
  return sortOptions.find(item => item.value === value)?.label || '平均播放'
}

const filterContextText = computed(() => {
  const filters = summary.value.filters || {}
  const parts = [
    filters.platform ? platformName(filters.platform) : '全部平台',
    filters.account || '全部账号',
  ]
  if (filters.start_date || filters.end_date) {
    parts.push(`${filters.start_date || '最早'} 至 ${filters.end_date || '最新'}`)
  } else {
    parts.push('全部时间')
  }
  if (filters.min_plays !== null && filters.min_plays !== undefined && filters.max_plays !== null && filters.max_plays !== undefined) {
    parts.push(`播放量 ${formatNum(filters.min_plays)}–${formatNum(filters.max_plays)}`)
  } else if (filters.min_plays !== null && filters.min_plays !== undefined) {
    parts.push(`播放量 ≥ ${formatNum(filters.min_plays)}`)
  } else if (filters.max_plays !== null && filters.max_plays !== undefined) {
    parts.push(`播放量 ≤ ${formatNum(filters.max_plays)}`)
  } else {
    parts.push('播放量不限')
  }
  parts.push(`${sortFieldLabel(filters.sort_by)}${filters.sort_order === 'asc' ? '升序' : '降序'}`)
  return parts.join(' · ')
})

function buildSummaryParams() {
  const params = {
    sort_by: filterDraft.value.sortBy || 'avg_plays',
    sort_order: filterDraft.value.sortOrder || 'desc',
  }
  const account = selectedAccountOption()
  const platform = account?.type || Number(filterDraft.value.platform || 0)
  if (platform) params.platform = platform
  if (account) params.account = account.name
  if (Array.isArray(filterDraft.value.dateRange) && filterDraft.value.dateRange.length === 2) {
    params.start_date = filterDraft.value.dateRange[0]
    params.end_date = filterDraft.value.dateRange[1]
  }
  if (filterDraft.value.minPlays !== null && filterDraft.value.minPlays !== undefined) {
    params.min_plays = Number(filterDraft.value.minPlays)
  }
  if (filterDraft.value.maxPlays !== null && filterDraft.value.maxPlays !== undefined) {
    params.max_plays = Number(filterDraft.value.maxPlays)
  }
  return params
}

async function applyFilters() {
  const min = filterDraft.value.minPlays
  const max = filterDraft.value.maxPlays
  if (min !== null && min !== undefined && max !== null && max !== undefined && Number(min) > Number(max)) {
    ElMessage.warning('最低播放量不能大于最高播放量')
    return
  }
  await loadAll()
}

async function resetFilters() {
  filterDraft.value = createFilterDraft()
  await loadAll()
}

function formatNum(n) {
  const value = Number(n || 0)
  if (value >= 100000000) return (value / 100000000).toFixed(1).replace(/\.0$/, '') + '亿'
  if (value >= 10000) return (value / 10000).toFixed(1).replace(/\.0$/, '') + '万'
  return value.toLocaleString('zh-CN')
}

function formatTime(value) {
  if (!value) return ''
  return String(value).replace('T', ' ').slice(0, 16)
}

function jobStatusText(row) {
  if (row.status === 'pending' && row.retry_count > 0) return '重试中'
  if (row.status === 'pending') return '排队中'
  if (row.status === 'running') return '发布中'
  if (row.status === 'scheduled') return '等待定时'
  if (row.status === 'processing') return '平台处理中'
  if (row.status === 'submitted') return '已提交，未验证'
  if (row.status === 'draft') return '草稿'
  if (row.status === 'success') return '成功'
  if (row.status === 'partial_success') return '部分成功'
  if (row.status === 'cancelled') return '已取消'
  if (row.status === 'rejected') return '已驳回'
  return '失败'
}

function jobTagType(status) {
  if (status === 'success') return 'success'
  if (status === 'partial_success') return 'warning'
  if (['running','pending','scheduled','processing','submitted'].includes(status)) return 'warning'
  if (['cancelled','rejected','draft'].includes(status)) return 'info'
  return 'danger'
}

// ---- 子任务（账号级）明细 ----
const jobItems = ref({})
const jobProgress = ref({})
const itemsLoading = ref({})
const expandedJobIds = ref([])

function itemStatusText(status) {
  const map = {
    pending: '待发布', scheduled: '等待定时', running: '发布中',
    processing: '平台处理中', success: '成功', draft: '草稿',
    failed: '失败', skipped: '已跳过', cancelled: '已取消',
    // 平台没有发布后回查能力：已提交但未验证，既不是成功也不是失败。
    submitted: '已提交，未验证',
    // 进程在提交与写入结果之间崩溃：状态未知，需要人工确认。
    uncertain: '状态未知，待确认',
  }
  return map[status] || status
}

function postStateText(state) {
  const map = {
    draft: '草稿', scheduled: '已预约', uploading: '上传中', transcoding: '转码中',
    review: '审核中', published: '已发表', failed: '审核失败', removed: '已下架',
    unknown: '状态未知', submitted: '已提交，待回查', notfound: '未查到作品',
    private: '非公开'
  }
  return map[state] || state || '—'
}

function itemTagType(status) {
  const map = {
    success: 'success', failed: 'danger', running: 'warning', pending: 'info',
    scheduled: 'warning', processing: 'warning', draft: 'info', skipped: 'info',
    cancelled: 'info', submitted: 'warning', uncertain: 'warning',
  }
  return map[status] || 'info'
}

function publishStageText(stage, stageStatus) {
  const labels = {
    upload: '上传', push: '投递', transcoding: '转码', review: '审核',
    scheduled: '预约', success: '成功', notfound: '未查到', withdrawn: '下架',
    draft: '草稿',
    // 平台不支持发布后回查。
    unverified: '已提交未验证',
    // 审核/转码超过 24 小时，转入低频复查。
    timeout_review: '审核超时',
  }
  const states = { doing: '进行中', success: '完成', fail: '失败', submitted: '已提交' }
  const label = labels[stage]
  if (!label) return '—'
  if (stageStatus === 'submitted') return label
  return `${label} · ${states[stageStatus] || '处理中'}`
}

// 支持作品管理的平台（与后端 supports_remote_manage 一致）。
const REMOTE_MANAGE_PLATFORMS = [1, 2, 3]

function canManageWorks(job) {
  return REMOTE_MANAGE_PLATFORMS.includes(Number(job?.type))
}

function visibilityText(visibility) {
  const map = { public: '公开', draft: '草稿', private: '仅自己可见' }
  return map[visibility] || '公开'
}

function recordStatusText(status) {
    const labels = {
    success: '成功', running: '进行中', processing: '平台处理中',
    scheduled: '等待定时', draft: '草稿',
    partial_success: '部分成功', failed: '失败', cancelled: '已取消',
    rejected: '已驳回', submitted: '已提交，未验证',
  }
  return labels[status] || status || '—'
}

async function onExpandJob(row, expandedRows) {
  const rows = Array.isArray(expandedRows) ? expandedRows : []
  expandedJobIds.value = rows.map(item => item.id)
  if (!rows.includes(row)) return
  await loadJobItems(row.id)
}

async function loadJobItems(jobId, force = false) {
  if (!force && jobItems.value[jobId]) return
  if (!jobItems.value[jobId]) {
    itemsLoading.value = { ...itemsLoading.value, [jobId]: true }
  }
  try {
    const res = await http.get(`/publish/jobs/${jobId}/items`)
    jobItems.value = { ...jobItems.value, [jobId]: res.data.items || [] }
    jobProgress.value = { ...jobProgress.value, [jobId]: res.data.progress || null }
  } catch (error) {
    console.error('加载子任务失败:', error)
  } finally {
    itemsLoading.value = { ...itemsLoading.value, [jobId]: false }
  }
}

async function refreshJob(jobId) {
  const next = { ...jobItems.value }
  delete next[jobId]
  jobItems.value = next
  await loadAll()
}

function handleJobSelection(rows) {
  selectedJobIds.value = rows.map(row => row.id)
}

function clearJobSelection() {
  selectedJobIds.value = []
  jobTable.value?.clearSelection()
}

async function batchJobAction(action) {
  const labels = { retry: '重试失败子任务', cancel: '取消未开始任务', drafts: '发布草稿子任务' }
  try {
    await ElMessageBox.confirm(
      `确定对已选择的 ${selectedJobIds.value.length} 个任务执行“${labels[action]}”吗？`,
      labels[action],
      { confirmButtonText: '执行', cancelButtonText: '取消', type: action === 'cancel' ? 'warning' : 'info' },
    )
  } catch (error) {
    return
  }
  const suffixes = { retry: 'retry-failed', cancel: 'cancel', drafts: 'publish-drafts' }
  let ok = 0
  const errors = []
  for (const jobId of selectedJobIds.value) {
    try {
      await http.post(`/publish/jobs/${jobId}/${suffixes[action]}`)
      ok += 1
    } catch (error) {
      errors.push(`#${jobId}：${error.message || '失败'}`)
    }
  }
  if (ok) ElMessage.success(`已完成 ${ok}/${selectedJobIds.value.length} 个任务`)
  if (errors.length) ElMessage.warning(errors.slice(0, 3).join('；'))
  clearJobSelection()
  await loadAll()
}

async function cancelJob(row) {
  try {
    await http.post(`/publish/jobs/${row.id}/cancel`)
    ElMessage.success(`任务 #${row.id} 已取消（未开始的子任务不再发布）`)
    await refreshJob(row.id)
  } catch (error) {
    console.error('取消任务失败:', error)
  }
}

async function retryFailedJob(row) {
  try {
    const res = await http.post(`/publish/jobs/${row.id}/retry-failed`)
    ElMessage.success(res.msg || '已重新排队失败的子任务')
    await refreshJob(row.id)
  } catch (error) {
    console.error('重试失败子任务失败:', error)
  }
}

async function publishDrafts(row) {
  try {
    const res = await http.post(`/publish/jobs/${row.id}/publish-drafts`)
    ElMessage.success(res.msg || '已把草稿转为待发布')
    await refreshJob(row.id)
  } catch (error) {
    console.error('草稿转发布失败:', error)
  }
}

async function deleteRemotePost(job, item) {
  try {
    await ElMessageBox.confirm(
      `将永久删除${platformName(job.type)}作品 ${item.remote_id}。\n账号：${item.account_name || '未知'}；任务：#${job.id}。\n删除后无法在平台恢复。`,
      '确认删除平台作品',
      {
        type: 'warning',
        confirmButtonText: '确认删除',
        cancelButtonText: '取消',
        distinguishCancelAndClose: true,
      },
    )
  } catch (action) {
    if (action === 'cancel' || action === 'close') return
    return
  }
  try {
    const res = await http.delete(
      `/publish/jobs/${job.id}/items/${item.id}/remote-post`,
      null,
      { data: { remoteId: item.remote_id } },
    )
    ElMessage.success(res.msg || '平台作品已删除')
    await loadAll()
    const detail = await http.get(`/publish/jobs/${job.id}/items`)
    jobItems.value = { ...jobItems.value, [job.id]: detail.data.items || [] }
    jobProgress.value = { ...jobProgress.value, [job.id]: detail.data.progress || null }
  } catch (error) {
    ElMessage.error(error.message || '删除平台作品失败')
  }
}

function parseStoredJson(value, fallback) {
  try {
    return JSON.parse(value)
  } catch (_error) {
    return fallback
  }
}

function openReplacement(job, item) {
  const extra = parseStoredJson(job.extra || '{}', {})
  const tags = parseStoredJson(job.tags || '[]', [])
  replaceSourceJob.value = job
  replaceItem.value = item
  replaceForm.value = {
    title: job.title || '',
    tags: Array.isArray(tags) ? tags.join(', ') : String(tags || ''),
    desc: extra.desc || '',
  }
  replaceDialog.value = true
}

async function submitReplacement() {
  if (!replaceSourceJob.value || !replaceItem.value || replaceSubmitting.value) return
  const title = replaceForm.value.title.trim()
  const tags = replaceForm.value.tags
    .replace(/，/g, ',')
    .split(',')
    .map(item => item.trim().replace(/^#/, ''))
    .filter(Boolean)
  if (!title) {
    ElMessage.warning('更正后的标题不能为空')
    return
  }
  if (tags.length > 8) {
    ElMessage.warning('视频号话题最多 8 个')
    return
  }
  replaceSubmitting.value = true
  try {
    const res = await http.post(
      `/publish/jobs/${replaceSourceJob.value.id}/items/${replaceItem.value.id}/replacement`,
      { title, tags, desc: replaceForm.value.desc },
    )
    ElMessage.success(res.msg || '替换任务已排队')
    replaceDialog.value = false
    await loadAll()
  } catch (error) {
    ElMessage.error(error.message || '创建替换任务失败')
  } finally {
    replaceSubmitting.value = false
  }
}

// 仍在流转中的任务状态：只有这些任务展开时，子项才需要继续轮询刷新。
const ACTIVE_JOB_STATUSES = ['pending', 'running', 'pending_review', 'scheduled', 'processing']

async function loadSummary() {
  if (hasNoAccounts.value) return
  const stats = await http.get('/stats/summary', buildSummaryParams())
  summary.value = stats.data
}

async function loadJobs() {
  if (hasNoAccounts.value) return
  const jobResult = await http.get('/jobs', { page: jobPage.value, page_size: 50 })
  jobs.value = jobResult.data
  jobPagination.value = jobResult.pagination || jobPagination.value
  // 只刷新展开且仍在流转中的任务子项，终态任务不再反复拉取
  const activeIds = expandedJobIds.value.filter((id) => {
    const job = jobs.value.find((item) => String(item.id) === String(id))
    return job && ACTIVE_JOB_STATUSES.includes(job.status)
  })
  if (activeIds.length) await Promise.all(activeIds.map((jobId) => loadJobItems(jobId, true)))
}

async function loadSideInfo() {
  if (hasNoAccounts.value) return
  const [accountResult, unmatchedResult, notifyResult] = await Promise.all([
    http.get('/account-status'),
    http.get('/stats/unmatched'),
    http.get('/notify/status'),
  ])
  accountStatus.value = accountResult.data
  unmatched.value = unmatchedResult.data
  notify.value = notifyResult.data
}

async function loadStats() {
  if (hasNoAccounts.value) return
  await Promise.all([loadSummary(), loadTrend(), loadFunnel()])
}

async function loadAll() {
  if (hasNoAccounts.value) return
  try {
    await Promise.all([loadSummary(), loadJobs(), loadSideInfo(), loadTrend(), loadFunnel()])
    await Promise.all(expandedJobIds.value.map((jobId) => loadJobItems(jobId, true)))
  } catch (error) {
    console.error(error)
  }
}

async function triggerPatrol() {
  patrolling.value = true
  try {
    await http.post('/patrol/run')
    ElMessage.success('账号检查已开始')
    setTimeout(loadAll, 15000)
  } finally {
    patrolling.value = false
  }
}

async function testNotify() {
  try {
    await http.post('/notify/test')
    ElMessage.success('测试通知已发送')
  } catch (e) {
    ElMessage.error(e.message || '通知发送失败')
  }
}

function openLink(row) {
  linkStats.value = row
  linkRecordId.value = null
  linkDialog.value = true
}

async function linkContent() {
  if (!linkStats.value || !linkRecordId.value) return
  try {
    await http.post('/stats/link', { stats_id: linkStats.value.id, record_id: linkRecordId.value })
    ElMessage.success('关联成功')
    linkDialog.value = false
    await loadAll()
  } catch (error) {
    ElMessage.error(error.message || '关联失败')
  }
}

async function triggerSync() {
  if (syncing.value) return
  if (syncPollTimer) clearInterval(syncPollTimer)
  try {
    const response = await http.post('/stats/run')
    summary.value.sync = response.data || {running: true}
    ElMessage.success(response.msg || '数据同步已开始')
    syncPollTimer = setInterval(async () => {
      await loadAll()
      if (!summary.value.sync?.running) {
        clearInterval(syncPollTimer)
        syncPollTimer = null
        const result = summary.value.sync?.last_result
        if (result) {
          ElMessage.success('同步完成，更新 ' + (result.saved || 0) + ' 条作品数据')
        }
      }
    }, 4000)
  } catch (error) {
    console.error(error)
  }
}

function clearSyncPolling() {
  if (syncPollTimer) {
    clearInterval(syncPollTimer)
    syncPollTimer = null
  }
}

let initialLoadFinished = false

// 分三档轮询：任务队列快刷、账号/待关联/通知中速、统计看板慢刷。
// useLivePolling 保证上一轮跑完才排下一轮，且页面隐藏/停用时自动停表。
useLivePolling(loadJobs, { interval: 10000, isActive: () => !hasNoAccounts.value })
useLivePolling(loadSideInfo, { interval: 30000, isActive: () => !hasNoAccounts.value })
useLivePolling(loadStats, { interval: 60000, isActive: () => !hasNoAccounts.value })

onMounted(async () => {
  try {
    await accountStore.loadAccounts()
  } catch (error) {
    console.error('加载账号列表失败:', error)
  }
  await loadAll()
  initialLoadFinished = true
})
onActivated(async () => {
  if (initialLoadFinished) await loadAll()
})
onDeactivated(clearSyncPolling)
onUnmounted(clearSyncPolling)
</script>

<style scoped>
.publish-records { padding: 8px 4px; }
.account-alert { margin-bottom: 16px; }
.toolbar { margin-bottom: 16px; display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.toolbar-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.sync-time { color: #909399; font-size: 12px; margin-right: 4px; }
.filter-card {
  margin-bottom: 16px;
  border-color: #e4eaf2;
  position: sticky;
  top: -32px;
  z-index: 8;
  background: #fff;
  box-shadow: 0 8px 24px rgba(31, 45, 61, 0.08);
}
.filter-card :deep(.el-card__body) { padding: 14px 16px 12px; }
.filter-heading { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 10px; }
.filter-heading > div { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; }
.filter-heading strong { color: #303133; font-size: 14px; }
.filter-heading span { color: #909399; font-size: 12px; }
.filter-form { display: flex; align-items: flex-start; gap: 2px 10px; flex-wrap: wrap; }
.filter-form :deep(.el-form-item) { margin-right: 8px; margin-bottom: 8px; }
.filter-form :deep(.el-form-item__label) { padding-right: 7px; color: #606266; }
.play-range, .sort-controls { display: flex; align-items: center; gap: 6px; }
.play-range :deep(.el-input-number) { width: 92px; }
.play-range > span { color: #909399; font-size: 12px; }
.filter-actions { margin-left: auto; }
.filter-context { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; color: #909399; font-size: 12px; }
.section-heading { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.section-context { color: #909399; font-size: 12px; font-weight: normal; }
.account-name { display: block; color: #303133; font-weight: 500; }
.platform-tag { margin-top: 3px; }
.topic-empty-hint { display: block; max-width: 560px; margin-top: 6px; color: #909399; line-height: 1.5; }
.metric-grid { display: grid; grid-template-columns: repeat(4, minmax(150px, 1fr)); gap: 14px; margin-bottom: 16px; }
.metric-card { background: linear-gradient(135deg, #f7faff 0%, #fff 100%); border: 1px solid #e7edf5; border-radius: 10px; padding: 16px 18px; display: flex; flex-direction: column; gap: 5px; }
.metric-card strong { font-size: 28px; color: #1f2d3d; line-height: 1.2; }
.metric-card small { color: #909399; }
.metric-label { color: #606266; font-size: 13px; }
.panel-card { margin-bottom: 16px; }
.top-card :deep(.el-card__body) { padding-top: 8px; }
.strong-num { color: #f56c6c; font-weight: 600; }
.topic-tag { margin-right: 4px; }
.expand-stats { padding: 10px 28px 14px; }
.job-items { padding: 6px 14px 10px; }
.job-bulk-bar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 10px; padding: 10px 12px; color: #606266; border: 1px solid #d9ecff; border-radius: 7px; background: #f4f9ff; font-size: 13px; }
.job-bulk-bar strong { color: #409eff; }
.job-items-hint { font-size: 12px; color: #909399; margin-bottom: 6px; }
.delete-error { color: #f56c6c; font-size: 11px; line-height: 1.4; margin-top: 4px; }
.muted-action { color: #c0c4cc; }
.publish-link { color: #409eff; text-decoration: none; }
.publish-link:hover { text-decoration: underline; }
.replace-source { color: #606266; font-family: ui-monospace, SFMono-Regular, Consolas, monospace; }
.panel-row { margin-bottom: 16px; }
.growth-up { color: #67c23a; font-weight: 600; }
.growth-down { color: #f56c6c; font-weight: 600; }
.funnel-stage {
  display: flex; align-items: center; gap: 10px;
  padding: 9px 2px; border-bottom: 1px dashed #ebeef5;
  font-size: 13px;
}
.funnel-stage:last-of-type { border-bottom: none; }
.funnel-name { flex: 1; color: #606266; }
.funnel-count { font-weight: 600; color: #303133; }
.funnel-rate { width: 68px; text-align: right; color: #909399; font-size: 12px; }
.funnel-hint { margin-top: 10px; font-size: 11px; color: #909399; line-height: 1.5; }
@media (max-width: 900px) {
  .filter-card { position: static; box-shadow: none; }
  .metric-grid { grid-template-columns: repeat(2, minmax(140px, 1fr)); }
  .filter-actions { margin-left: 0; }
  .filter-heading { align-items: flex-start; flex-direction: column; gap: 4px; }
}
@media (min-width: 901px) and (max-width: 1100px) {
  .filter-card { top: -24px; }
}
@media (max-width: 520px) {
  .metric-grid { grid-template-columns: 1fr; }
  .filter-form :deep(.el-form-item) { width: 100%; margin-right: 0; }
  .filter-form :deep(.el-select), .filter-form :deep(.el-date-editor) { width: 100% !important; }
  .section-heading { align-items: flex-start; flex-direction: column; gap: 4px; }
}
</style>
