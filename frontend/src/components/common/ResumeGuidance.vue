<template>
  <div class="resume-guidance" data-test="resume-guidance">
    <div class="reason">{{ guidance.message }}</div>
    <div class="next">
      <span class="step">{{ guidance.nextStep }}</span>
      <el-button
        v-if="guidance.action === 'restart'"
        size="small"
        type="primary"
        plain
        data-test="resume-restart"
        @click="emit('action', 'restart')"
      >
        重新发起
      </el-button>
      <el-button
        v-else-if="guidance.action === 'rerun'"
        size="small"
        type="warning"
        plain
        data-test="resume-rerun"
        @click="emit('action', 'rerun')"
      >
        重新运行
      </el-button>
      <el-button
        v-else-if="guidance.action === 'settings'"
        size="small"
        type="primary"
        plain
        data-test="resume-settings"
        @click="emit('action', 'settings')"
      >
        前往设置
      </el-button>
      <el-button
        v-else-if="guidance.action === 'refresh'"
        size="small"
        data-test="resume-refresh"
        @click="emit('action', 'refresh')"
      >
        刷新状态
      </el-button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'

import {
  resumeGuidance,
  type ResumeAction,
  type ResumeFailure,
} from '../../stores/jobCenter'

const props = defineProps<{ failure: ResumeFailure }>()
const emit = defineEmits<{ action: [kind: ResumeAction] }>()

const guidance = computed(() => resumeGuidance(props.failure))
</script>

<style scoped>
.resume-guidance {
  margin-top: 8px;
  padding: 8px 10px;
  border-radius: 4px;
  background: var(--el-color-danger-light-9);
  border: 1px solid var(--el-color-danger-light-7);
  font-size: 12px;
  line-height: 1.6;
}
.reason {
  color: var(--el-color-danger);
}
.next {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 2px;
}
.step {
  flex: 1;
  color: var(--el-text-color-secondary);
}
</style>
