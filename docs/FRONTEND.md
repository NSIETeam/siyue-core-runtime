# 前端接入

目标：让诊断站和教研室的数据从「只在这台电脑的浏览器里」变成「老师的账号里」，
而且**业务代码一行都不用改**。

## 1. 为什么能不改代码

现有前端全是同步调用 localStorage：

```js
const raw = SiyueStorage.getItem('students');   // 同步
SiyueStorage.setItem('students', JSON.stringify(list));
```

改成 `await fetch(...)` 要动几十处调用点，还会引入「保存中」这类新状态。
所以适配层做成**同步读缓存 + 异步落库**：

- `getItem` 立即返回内存里的值（启动时把该命名空间全量拉下来）
- `setItem` 立即更新缓存，30ms 内的连续写入合并成一次 PUT
- 网络不可用时退回 localStorage，页面照常可用，不会卡死

```html
<script>window.SIYUE_API = {base: '/api'};</script>
<script src="/assets/siyue-client.js"></script>
<script>
  const store = await SiyueApi.localStorage('diagnostics:students', {mirror: true});
  store.getItem('list');            // 同步
  store.setItem('list', [/* … */]); // 同步生效，后台落库
  await store.flush();              // 需要确认已落库时再 await
</script>
```

`mirror: true` 表示「localStorage 也照写」。**迁移期建议开着**：
后端挂了老师的工作不中断，数据也不会丢。

## 2. 诊断站：已经开好开关（默认关闭）

`assets/platform.js` 里的 `storage()` 已支持后端，但默认走老路。开启需要两步：

```html
<!-- 1. 在页面里，platform.js 之前 -->
<script>window.SiyueBackend = 'api';</script>
<script>window.SIYUE_API = {base: '/api'};</script>
<script src="../assets/siyue-client.js"></script>
```

```python
# 2. deploy/production/build.py 把 web/siyue-client.js 一起打进发布包
```

开启后的行为：

| 场景 | 表现 |
|---|---|
| 首次启用 | 自动把该账号浏览器里已有的数据推一次到服务端，标记 `backend-migrated.v1`，不重复推 |
| 正常读写 | 写 localStorage + 写后端；读优先缓存，缓存没有读本地 |
| 后端 5xx / 断网 | 自动 `offline`，只写本地，不报错；恢复后下次写入自动补 |
| 两个标签页同时改 | 后写的一方收到 409，页面派发 `siyue:conflict` 事件，缓存纠正为服务端版本 |
| 换设备 / 清缓存 | 数据从服务端拉回 |

命名空间：`diagnostics:<staff key>`（`sessionStorage` 用 `diagnostics:<key>:session`）。

## 3. 教研室

教研室没有 `platform.js` 那样的统一入口，需要在自己的 store 里换一次实现。
`js/store.js` 是对外读写入口，改这一个文件即可：

```js
// 原来
const store = { get(k){ return localStorage.getItem(k); }, set(k,v){ localStorage.setItem(k,v); } };

// 改成
const NS = 'edu:' + (currentTeacherId || 'local');
let backend = null;                       // 异步初始化，页面同步逻辑不受影响
SiyueApi.localStorage(NS, {mirror: true}).then(s => { backend = s; });
const store = {
  get(k) { return backend ? backend.getItem(k) : localStorage.getItem(k); },
  set(k, v) { backend ? backend.setItem(k, v) : localStorage.setItem(k, v); },
};
```

讲义、挑题结果这类需要按字段统计的，建议直接改用类型化接口，别再走文档层：

```js
await SiyueApi.post('/lectures', {course_code: 'S7A', lesson_no: 3, title: '分数应用', payload: book});
await SiyueApi.put(`/lectures/${id}/items`, {items: [{key: 'cnm_p010_q1', role: 'example'}]});
const job = await SiyueApi.get(`/jobs/${jobId}`);          // 逐讲状态
```

## 4. 迁移路径：文档层 → 类型化表

判断标准一句话：**某个字段需要 `WHERE` 或 `GROUP BY`，它就不该留在文档里。**

| 数据 | 现在 | 目标 |
|---|---|---|
| 学生档案 | `core.document` 的 `diagnostics:*:students` | `diag.profile` + `/profiles` |
| 试卷诊断 | 部分已入库（`diag.paper`） | 逐题走 `/papers/{id}/items`，报告走 `report` |
| 错题本 | `core.document` | `diag.wrong_item` + `/wrongs` |
| 讲义 | `core.document` | `edu.lecture` + `edu.lecture_item` |
| 诊断历史 | `core.document` | `core.event`（`system=diag`） |
| 界面偏好（折叠状态等） | `core.document` | **留在文档层**，不需要统计 |

前三项迁完，看板就能用 `siyue stats` 直接出数，不用再把每个学生的 JSON 拉下来在前端算。

## 5. 幂等与重试

`setItem` 的落库是后台重试的：网络失败的键会留在队列里，下次写入时一起重发。
如果一次操作必须「确定成功」，用类型化接口显式 await：

```js
await SiyueApi.post('/events', {system:'diag', event_key: id, action: 'diagnostic_completed'});
```

`event_key` 由前端生成一次，重复提交服务端返回 `{duplicate: true}`，不会多记一笔。
这是诊断站「断网补报操作记录」那条链路的正确接法。
