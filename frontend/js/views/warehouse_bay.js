import { api } from "../api.js";
const { ref, onMounted, defineComponent } = Vue;

const VERSION_MUTEX_KEY = "版本入仓互斥";

export function createWarehouseBay() {
  return defineComponent({
    name: "WarehouseBay",
    setup() {
      const bays = ref([]);
      const puts = ref([]);
      const bayForm = ref({ bay_code: "", capacity: 200 });
      const putForm = ref({ inspect_lot_id: 1, bay_code: "W-A1", qty: 5, lock_key: VERSION_MUTEX_KEY });
      const msg = ref("");
      async function load() {
        const res = await api("/api/warehouse");
        bays.value = res.bays || [];
        puts.value = res.puts || [];
      }
      async function createBay() {
        try {
          msg.value = "";
          await api("/api/warehouse/bays", { method: "POST", body: bayForm.value });
          await load();
        } catch (e) { msg.value = e.message; }
      }
      async function put() {
        msg.value = "";
        try {
          // 页面路径与服务端同一条锁册键：先抢「版本入仓互斥」，再提交正式入仓
          await api("/api/locks/acquire", {
            method: "POST",
            body: { lock_key: VERSION_MUTEX_KEY, ttl_seconds: 180 },
          });
          await api("/api/warehouse/puts", { method: "POST", body: putForm.value });
          await load();
        } catch (e) { msg.value = e.message; }
      }
      function versionText(p) {
        if (!p.seal_version_id) return "缺新版外键";
        return `V${p.seal_version_no || "?"} #${p.seal_version_id}`;
      }
      onMounted(load);
      return { bays, puts, bayForm, putForm, msg, VERSION_MUTEX_KEY, load, createBay, put, versionText };
    },
    template: `
    <div class="panel">
      <h3>货位仓</h3>
      <p class="muted">入仓正确性钉在路径上：服务端在同一事务内比对检选批次钉住的封存版本与现行新版，串版/缺新版外键一律拒入且正式货位零落笔；入仓行强制钉新版外键。</p>
      <div class="row">
        <div><label>货位码</label><input v-model="bayForm.bay_code" /></div>
        <div><label>容量</label><input type="number" v-model.number="bayForm.capacity" /></div>
        <div><label>&nbsp;</label><button class="primary" @click="createBay">新货位</button></div>
      </div>
      <div class="row" style="margin-top:10px">
        <div><label>检选批次ID</label><input type="number" v-model.number="putForm.inspect_lot_id" /></div>
        <div><label>货位</label><input v-model="putForm.bay_code" /></div>
        <div><label>数量</label><input type="number" v-model.number="putForm.qty" /></div>
        <div><label>互斥锁</label><span class="muted">{{ putForm.lock_key }}</span></div>
        <div><label>&nbsp;</label><button class="ghost" @click="put">抢锁并入仓</button></div>
      </div>
      <p class="tag-bad" v-if="msg">{{ msg }}</p>
    </div>
    <div class="grid">
      <div class="panel" v-for="b in bays" :key="b.id">
        <strong>{{ b.bay_code }}</strong>
        <p class="muted">已用 {{ b.used }} / {{ b.capacity }}</p>
      </div>
    </div>
    <div class="panel">
      <h3>正式入仓行（钉封存版本外键）</h3>
      <table>
        <thead><tr><th>入仓ID</th><th>检选批次</th><th>窑次</th><th>货位</th><th>数量</th><th>钉住封存版本</th><th>时间</th></tr></thead>
        <tbody>
          <tr v-for="p in puts" :key="p.id">
            <td>{{ p.id }}</td>
            <td>#{{ p.inspect_lot_id }}<span class="muted" v-if="p.lot_grade"> {{ p.lot_grade }}</span></td>
            <td>{{ p.run_no || p.lot_firing_id }}</td>
            <td>{{ p.bay_code }}</td>
            <td>{{ p.qty }}</td>
            <td :class="p.seal_version_id ? 'tag-ok' : 'tag-bad'">{{ versionText(p) }}</td>
            <td class="muted">{{ p.created_at }}</td>
          </tr>
        </tbody>
      </table>
    </div>`,
  });
}
