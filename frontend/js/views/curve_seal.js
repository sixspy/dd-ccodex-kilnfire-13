import { api } from "../api.js";
const { ref, onMounted, defineComponent } = Vue;

const VERSION_MUTEX_KEY = "版本入仓互斥";

export function createCurveSeal() {
  return defineComponent({
    name: "CurveSeal",
    setup() {
      const firingId = ref(2);
      const data = ref({ points: [], seal: null, seal_versions: [], shadow_edits: [] });
      const point = ref({ minute_offset: 0, temp_c: 25, use_stub: false });
      const upgradeNote = ref("");
      const msg = ref("");
      async function load() {
        data.value = await api(`/api/curves/${firingId.value}`);
      }
      async function addPoint() {
        try {
          await api(`/api/curves/${firingId.value}/points`, { method: "POST", body: point.value });
          await load();
        } catch (e) { msg.value = e.message; }
      }
      async function acquire(key = "curve-seal") {
        await api("/api/locks/acquire", { method: "POST", body: { lock_key: key, ttl_seconds: 180 } });
      }
      async function seal() {
        try {
          msg.value = "";
          await acquire("curve-seal");
          await api(`/api/curves/${firingId.value}/seal`, { method: "POST", body: { lock_key: "curve-seal" } });
          await load();
        } catch (e) { msg.value = e.message; }
      }
      async function upgradeVersion() {
        try {
          msg.value = "";
          // 升版与货位入仓抢同一把锁册键：版本入仓互斥
          await acquire(VERSION_MUTEX_KEY);
          await api(`/api/curves/${firingId.value}/seal-upgrade`, {
            method: "POST",
            body: { lock_key: VERSION_MUTEX_KEY, change_note: upgradeNote.value },
          });
          upgradeNote.value = "";
          await load();
        } catch (e) { msg.value = e.message; }
      }
      async function shadow() {
        try {
          await api(`/api/curves/${firingId.value}/shadow-edit`, { method: "POST", body: { minute_offset: point.value.minute_offset, temp_c: point.value.temp_c } });
          await load();
        } catch (e) { msg.value = e.message; }
      }
      onMounted(load);
      return {
        firingId, data, point, upgradeNote, msg, VERSION_MUTEX_KEY,
        load, addPoint, seal, upgradeVersion, shadow,
      };
    },
    template: `
    <div class="panel">
      <h3>测温曲线封存</h3>
      <div class="row">
        <div><label>窑次ID</label><input type="number" v-model.number="firingId" @change="load" /></div>
        <div><label>分钟</label><input type="number" v-model.number="point.minute_offset" /></div>
        <div><label>温度</label><input type="number" v-model.number="point.temp_c" /></div>
        <div><label>用测温桩</label><select v-model="point.use_stub"><option :value="false">否</option><option :value="true">是</option></select></div>
        <div><label>&nbsp;</label><button class="primary" @click="addPoint">写入测温点</button></div>
        <div><label>&nbsp;</label><button class="ghost" @click="seal">封存曲线 V1</button></div>
        <div><label>&nbsp;</label><button class="ghost" @click="shadow">影子改点</button></div>
      </div>
      <div class="row" style="margin-top:10px">
        <div style="flex:2"><label>升版说明（细项封存升版）</label><input v-model="upgradeNote" placeholder="如：复核峰温段后换发新版本" /></div>
        <div><label>&nbsp;</label><button class="primary" @click="upgradeVersion">封存升版（抢{{ VERSION_MUTEX_KEY }}）</button></div>
      </div>
      <p class="tag-bad" v-if="msg">{{ msg }}</p>
      <p class="muted" v-if="data.seal">
        现行封存版本 <strong>V{{ data.seal.version_no || 1 }}</strong>
        （seal#{{ data.seal.id }}）· 封存戳 {{ data.seal.seal_token }} · 峰温 {{ data.seal.peak_c }}
      </p>
      <p class="muted" v-if="data.seal_versions && data.seal_versions.length">
        版本序列：
        <span v-for="v in data.seal_versions" :key="v.id"
              :class="v.is_current ? 'tag-ok' : 'muted'">
          V{{ v.version_no }}#{{ v.id }}{{ v.is_current ? '·现行' : '·已被取代' }}　</span>
      </p>
      <p class="muted">升版后旧版本仍留痕；出窑检选若仍读旧版，货位仓同事务判串版并拒入，正式货位零落笔。</p>
    </div>
    <div class="panel">
      <table>
        <thead><tr><th>分钟</th><th>温度</th><th>来源</th></tr></thead>
        <tbody><tr v-for="p in data.points" :key="p.id"><td>{{ p.minute_offset }}</td><td>{{ p.temp_c }}</td><td>{{ p.source }}</td></tr></tbody>
      </table>
    </div>`,
  });
}
