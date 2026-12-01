# 不停屏核照

## 展次和派单

启用核照时，在新库的展次种子 JSON 顶层加 `"capture_badges": true`。未设此项的展次照常播放。展次重开沿用原启用设置。原图、校样、派画、交件和实显查询沿用 README 的接口。角标属于屏端输出，固定校样的像素保持原样。一次实显从派单首次被采用起，到该屏换掉它为止。相同画面号可在不同派单上形成不同实显。

## 办理接口

| 操作 | 请求 |
| --- | --- |
| 开单 | `POST /capture-windows`，传 `session_id`、`position`、`request_id`、`dispatch_ids`。例 `{"session_id":"gallery-day","position":"left","request_id":"AB","dispatch_ids":[1,2]}` |
| 查单 | `GET /capture-windows/{request_id}?session_id=gallery-day` |
| 签回 | `POST /capture-windows/{request_id}/report`，例 `{"session_id":"gallery-day","badge":"black"}` |
| 撤单 | `POST /capture-windows/{request_id}/cancel`，传 `session_id` |

办理号在展次内使用，开单的 `dispatch_ids` 为两个不同的正整数。开单时，候选须是该屏实际前画或尚未出画的派单，包括已登记但尚未送达的派单。开单不保证候选将来一定亮屏。已退出前槽的实显仍可用于旧单的签回。每张未结单的两候选始终需要不同的角标颜色。

成功返回 200 和单据视图。视图包含 `session_id`、`position`、`request_id`、`dispatch_ids`、`policy`、`status`、`receipt`。`policy` 为 `fixed` 或 `relabel`，`status` 为 `open`、`signed` 或 `cancelled`。未签回时 `receipt` 为 `null`。签回原执包含 `badge`、`dispatch_id`、`frame_id` 和 `first_shown_pulse`。同参重投开单返回原单的当前视图，重复撤已撤单返回该单视图。签回成功后同码可领原执。请求格式错误返回 400。未知展次、屏位、派单或核照单返回 404。已知对象的资格冲突、已用号改参、已签单改码或撤单、已撤单补报均返回 409。无对应取照事实的合法颜色返回 409，仍可补报。

## 走拍与取照

启用核照的展次，在原 `POST /pulses` 的每项 `screens` 中回报 `badge` 和 `capture_request_ids`。有前画时颜色为 `black` 或 `white`，空前槽用 `null`，无获准单时单号数组为空。固定口径使同一次实显的角标颜色保持到离开前槽。可重标口径只允许在该实显未向任何仍未结单开放过取照时，于新拍重新显示角标。曾对仍未结单开放的颜色仍是该单可签回的依据，离屏也有效。仅改角标时，画面的首次实显拍照旧，本拍 `shown` 不增加一次换画。

夹具把新拍输出作为相机当时所见。某单只在该拍 `capture_request_ids` 包含原单号时可以取照，签回请求只带展次和颜色。重投已见拍，返回原来完整的拍后结果。原结果里列出的单号说明当拍发生过什么，重投不会发出新的取照资格。

## 本地演练

`python3 -B -m samples.capture_camera` 走普通展次，暂扣同一左画面的四笔派单，第10、11拍依次实际采用 A、B，右屏也在第11拍换画。重开后读取原拍及分屏实显。`python3 -B -m samples.capture_camera --feature` 使用启用核照的种子。夹具读取新拍角标，扣住报码直到换画、重开，再交回原单。

第一组先开 A–B、C–D、B–D，再试开 A–D。前三单可同时兑现，末单拒绝。第10拍只有 A 的颜色已开放给 A–B，此时另一色不能签回。第11拍换画后，迟报 A 的颜色仍须签回第10拍的 A。

第二组先开 A–B、A–C，A、B 依次出画，再签结 A–B。B 仍是当前前画，A–C 仍未结。此时开 B–C，固定口径拒收，可重标口径受理。可重标时，复领第11拍仍不能给 B–C 取照。若第12拍仍显示 B，应以新角标开放 B–C，从第12拍拍到的颜色签回时仍认 B 的首次实显拍11。随后 C 的颜色须与 A 的相反，A–C 的旧照及 A–B 的原执均可领取。

`.pointwise-runtime.json` 使用 API 运行清单。`start` 启动本服务，`readiness_path` 查询样例展次。命令项以 argv 提供，`setup` 可为空。`verify` 执行回归，`demo` 展示可核对的实际业务结果。
