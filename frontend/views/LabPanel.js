(function (global) {
  const { defineComponent, ref, onMounted } = Vue;

  global.LabPanel = defineComponent({
    template: `
      <div class="panel-page">
        <h2 style="margin-top:0">色样比对实验室</h2>
        <p class="lot-meta">ΔE 须在容差内方可锁定配方；试磨批次不得标可售色号。</p>
        <div class="panel-grid">
          <div class="panel-card">
            <h3>色样比对</h3>
            <div class="field"><label>批次 ID</label><input v-model.number="sw.lot_id" type="number" /></div>
            <div class="field"><label>目标 L/a/b</label>
              <motion-input-triple v-model="sw.target" />
            </div>
            <div class="field"><label>实测 L/a/b</label>
              <motion-input-triple v-model="sw.measured" />
            </div>
            <button class="btn primary" @click="compare">提交比对</button>
            <p v-if="compareResult" class="lot-meta">ΔE {{ compareResult.delta_e?.toFixed(2) }} · {{ compareResult.approved ? '通过' : '未通过' }}</p>
          </div>
          <div class="panel-card">
            <h3>配方锁定</h3>
            <div class="field"><label>批次 ID</label><input v-model.number="lockId" type="number" /></div>
            <button class="btn primary" @click="lock">锁定配方</button>
          </div>
          <div class="panel-card">
            <h3>参照色相库</h3>
            <table class="table-mini">
              <tr v-for="p in palette" :key="p.name">
                <td>{{ p.name }}</td>
                <td>{{ p.l }} / {{ p.a }} / {{ p.b }}</td>
              </tr>
            </table>
          </div>
          <div class="panel-card">
            <h3>基墨来源</h3>
            <div class="field"><label>批次 ID</label><input v-model.number="sourceLotId" type="number" /></div>
            <button class="btn" @click="loadSource">查来源</button>
            <p v-if="source" class="lot-meta" style="margin-top:6px">
              来源栏:{{ source.status }}
              <template v-if="source.active_binding">
                · 桶 {{ source.active_binding.barrel_no }} → {{ source.active_binding.base_ink_code }}
                ({{ source.active_binding.bound_by }} 绑)
              </template>
            </p>
          </div>
          <div class="panel-card">
            <h3>疑源单复核台</h3>
            <p class="lot-meta">影子疑源单不算已核对来源;升正只保留选定那支,另一支留在单里。</p>
            <table class="table-mini">
              <thead>
                <tr><th>单号</th><th>桶号</th><th>申请批号</th><th>内签批号</th><th>开单人</th><th>操作</th></tr>
              </thead>
              <tbody>
                <tr v-for="t in tickets" :key="t.id">
                  <td>#{{ t.id }}</td>
                  <td>{{ t.barrel_no }}</td>
                  <td>{{ t.claimed_base_ink_code }}</td>
                  <td>{{ t.lid_base_ink_batch }}</td>
                  <td>{{ t.opened_by }}</td>
                  <td>
                    <button class="btn" @click="promote(t, t.lid_base_ink_batch)">按内签升正</button>
                    <button class="btn" @click="promote(t, t.claimed_base_ink_code)">按申请升正</button>
                    <button class="btn danger" @click="reject(t)">驳回</button>
                  </td>
                </tr>
              </tbody>
            </table>
            <p v-if="!tickets.length" class="empty-hint">暂无待复核疑源单</p>
          </div>
        </div>
        <p v-if="message" class="error-banner" style="margin-top:1rem">{{ message }}</p>
      </div>
    `,
    components: {
      MotionInputTriple: {
        props: ["modelValue"],
        emits: ["update:modelValue"],
        template: `
          <div style="display:flex;gap:6px">
            <input type="number" step="0.1" :value="modelValue.l" @input="patch('l', $event.target.value)" />
            <input type="number" step="0.1" :value="modelValue.a" @input="patch('a', $event.target.value)" />
            <input type="number" step="0.1" :value="modelValue.b" @input="patch('b', $event.target.value)" />
          </div>
        `,
        methods: {
          patch(key, val) {
            const next = Object.assign({}, this.modelValue, { [key]: parseFloat(val) });
            this.$emit("update:modelValue", next);
          },
        },
      },
    },
    setup() {
      const sw = ref({
        lot_id: 2,
        target: { l: 38, a: 32, b: -28 },
        measured: { l: 39, a: 30, b: -26 },
      });
      const lockId = ref(2);
      const palette = ref([]);
      const message = ref("");
      const compareResult = ref(null);
      const sourceLotId = ref(1);
      const source = ref(null);
      const tickets = ref([]);

      async function loadPalette() {
        const data = await InkApi.palette();
        palette.value = data.references || [];
      }

      async function loadTickets() {
        const data = await InkApi.sourceTickets("open");
        tickets.value = data.tickets || [];
      }

      async function loadSource() {
        message.value = "";
        try {
          source.value = await InkApi.labSource(sourceLotId.value);
        } catch (e) {
          message.value = e.message;
        }
      }

      async function promote(t, chosen) {
        message.value = "";
        try {
          await InkApi.promoteTicket(t.id, chosen);
          message.value = "疑源单 #" + t.id + " 已按 " + chosen + " 原子升正";
          await loadTickets();
        } catch (e) {
          message.value = e.message;
        }
      }

      async function reject(t) {
        message.value = "";
        try {
          await InkApi.rejectTicket(t.id);
          message.value = "疑源单 #" + t.id + " 已驳回,用墨栏保持上一笔";
          await loadTickets();
        } catch (e) {
          message.value = e.message;
        }
      }

      async function compare() {
        message.value = "";
        try {
          const body = {
            lot_id: sw.value.lot_id,
            target_l: sw.value.target.l,
            target_a: sw.value.target.a,
            target_b: sw.value.target.b,
            measured_l: sw.value.measured.l,
            measured_a: sw.value.measured.a,
            measured_b: sw.value.measured.b,
          };
          compareResult.value = await InkApi.compareSwatch(body);
        } catch (e) {
          message.value = e.message;
        }
      }

      async function lock() {
        try {
          await InkApi.lockFormula(lockId.value);
          message.value = "批次 " + lockId.value + " 配方已锁定";
        } catch (e) {
          message.value = e.message;
        }
      }

      onMounted(() => {
        loadPalette();
        loadTickets();
      });
      return {
        sw,
        lockId,
        palette,
        compare,
        lock,
        message,
        compareResult,
        sourceLotId,
        source,
        tickets,
        loadSource,
        promote,
        reject,
      };
    },
  });
})(window);