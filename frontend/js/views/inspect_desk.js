import { api } from "../api.js";
const { ref, onMounted, defineComponent } = Vue;

export function createInspectDesk() {
  return defineComponent({
    name: "InspectDesk",
    setup() {
      const items = ref([]);
      const shadow = ref([]);
      // seal_version_id：检选页当前读到并钉住的封存版本号（curve_seals.id）
      const form = ref({
        firing_id: 1,
        grade: "优等",
        qty: 10,
        note: "",
        mode: "formal",
        lock_key: "inspect-write",
        seal_version_id: null,
      });
      const currentSeal = ref(null);
      const msg = ref("");

      async function load() {
        const res = await api("/api/inspect");
        items.value = res.items || [];
        shadow.value = res.shadow || [];
      }

      // 翻窑次时重新读现行封存版本，避免页面持旧版号去登记（假绿源头）
      async function loadCurrentVersion() {
        try {
          const res = await api(`/api/curves/${form.value.firing_id}`);
          currentSeal.value = res.seal || null;
          form.value.seal_version_id = currentSeal.value ? currentSeal.value.id : null;
        } catch (e) {
          currentSeal.value = null;
          form.value.seal_version_id = null;
        }
      }
      function onFiringChange() {
        loadCurrentVersion();
      }

      async function submit() {
        msg.value = "";
        try {
          if (form.value.mode === "formal") {
            // 提交前再刷一次现行版本，尽量把页面钉版对齐到最新封存
            await loadCurrentVersion();
            await api("/api/locks/acquire", {
              method: "POST",
              body: { lock_key: "inspect-write", ttl_seconds: 180 },
            });
          }
          await api("/api/inspect", { method: "POST", body: form.value });
          await load();
        } catch (e) { msg.value = e.message; }
      }

      function alignBadge(it) {
        if (it.enterable) return "ok";
        return "bad";
      }
      function alignText(it) {
        if (it.enterable) return `V${it.seal_version_no} 对齐·可入仓`;
        if (it.aligned_seal) {
          return `串版 V${it.seal_version_no || "缺"}→现V${it.current_version_no || "?"}·禁入仓`;
        }
        return "未对齐封存·禁入仓";
      }

      onMounted(() => {
        load();
        loadCurrentVersion();
      });
      return {
        items, shadow, form, currentSeal, msg,
        submit, load, onFiringChange, alignBadge, alignText,
      };
    },
    template: `
    <div class="panel">
      <h3>出窑检选</h3>
      <p class="muted">正式检选必须对齐<strong>现行封存版本</strong>；页面钉住读到的封存版本号，升版后旧批次一律标红「串版·禁入仓」，货位仓同事务拒入。影子模式写入旁路表。</p>
      <div class="row">
        <div><label>窑次ID</label><input type="number" v-model.number="form.firing_id" @change="onFiringChange" /></div>
        <div><label>等级</label><select v-model="form.grade"><option>优等</option><option>合格</option><option>次品</option><option>废品</option></select></div>
        <div><label>数量</label><input type="number" v-model.number="form.qty" /></div>
        <div><label>模式</label><select v-model="form.mode"><option value="formal">正式</option><option value="shadow">影子</option></select></div>
        <div>
          <label>钉住封存版本</label>
          <span class="muted" v-if="currentSeal">现行 V{{ currentSeal.version_no || 1 }}（seal#{{ currentSeal.id }}）</span>
          <span class="tag-bad" v-else>无现行封存</span>
        </div>
        <div><label>&nbsp;</label><button class="primary" @click="submit">登记检选</button></div>
      </div>
      <p class="tag-bad" v-if="msg">{{ msg }}</p>
    </div>
    <div class="panel">
      <table>
        <thead><tr><th>ID</th><th>窑次</th><th>等级</th><th>数量</th><th>检选钉版</th><th>现行版</th><th>版本对齐 / 入仓</th><th>操作者</th></tr></thead>
        <tbody>
          <tr v-for="it in items" :key="it.id">
            <td>{{ it.id }}</td><td>{{ it.run_no }}</td><td>{{ it.grade }}</td><td>{{ it.qty }}</td>
            <td>V{{ it.seal_version_no || "—" }}<span class="muted" v-if="it.seal_version_id"> #{{ it.seal_version_id }}</span></td>
            <td>V{{ it.current_version_no || "—" }}<span class="muted" v-if="it.current_seal_id"> #{{ it.current_seal_id }}</span></td>
            <td>
              <span :class="alignBadge(it) === 'ok' ? 'tag-ok' : 'tag-bad'"
                    :title="it.enterable ? '钉版与现行封存一致，允许入仓' : '封存版本与入仓行错位，禁止入仓'">
                {{ alignText(it) }}
              </span>
            </td>
            <td>{{ it.operator }}</td>
          </tr>
        </tbody>
      </table>
    </div>`,
  });
}
