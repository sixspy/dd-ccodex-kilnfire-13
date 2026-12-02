import { api } from "../api.js";
const { ref, onMounted, defineComponent } = Vue;

const ACTION_LABELS = {
  "curve.seal": "曲线首封",
  "curve.seal.upgrade": "封存升版",
  "curve.shadow": "影子改点",
  "inspect.formal": "正式检选",
  "inspect.shadow": "影子检选",
  "warehouse.bay": "新货位",
  "warehouse.put": "正式入仓(钉新版外键)",
  "warehouse.put.blocked": "串版入仓阻断",
  "firing.create": "开立窑次",
  "firing.start": "起烧",
  "firing.finish": "结束窑次",
  "kiln.create": "新建窑炉",
  "kiln.status": "窑炉状态",
};

export function createAuditLog() {
  return defineComponent({
    name: "AuditLog",
    setup() {
      const items = ref([]);
      async function load() { items.value = (await api("/api/audit?limit=200")).items || []; }
      function label(action) { return ACTION_LABELS[action] || action; }
      function blocked(it) { return it.action === "warehouse.put.blocked"; }
      onMounted(load);
      return { items, load, label, blocked };
    },
    template: `
    <div class="panel">
      <h3>操作审计</h3>
      <p class="muted">封存升版、正式检选钉版、入仓钉新版外键与串版阻断均在此留痕；页面只读，不提供篡改入口。</p>
      <button class="ghost" @click="load">刷新</button>
      <table>
        <thead><tr><th>时间</th><th>操作者</th><th>动作</th><th>实体</th><th>详情</th></tr></thead>
        <tbody>
          <tr v-for="it in items" :key="it.id">
            <td>{{ it.created_at }}</td>
            <td>{{ it.actor }}</td>
            <td :class="blocked(it) ? 'tag-bad' : ''">{{ label(it.action) }}<span class="muted">（{{ it.action }}）</span></td>
            <td>{{ it.entity }}</td>
            <td class="muted">{{ it.detail }}</td>
          </tr>
        </tbody>
      </table>
    </div>`,
  });
}
