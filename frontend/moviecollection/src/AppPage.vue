<script setup lang="ts">
import Page from './Page.vue'
defineProps<{api:any; pluginId?:string; navKey?:string}>()
</script>
<template><Page :api="api" :plugin-id="pluginId" :nav-key="navKey || 'main'" /></template>
