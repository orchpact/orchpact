# V1 执行架构

OrchFlow 源文件声明流程、具名端口、资源、影响和人工动作。编译器验证定义，生成 `orchpact.ir.v1` 指令表。格式化或注释不改变同一编译器产生的程序摘要。发布记录保留程序，实例还冻结输入、模型和插件绑定、预算与付款来源。[OrchFlow 1 规范](../spec/orchflow-v1.md)

| 层 | 执行职责 |
| --- | --- |
| 编译器 | 检查类型、分支、端口、影响和审核证据。按冻结输入得到允许的路径、结果类型与所需资源。 |
| 指令执行器 | 根据 `CALL`、`MATCH`、`AWAIT`、`ACCEPT`、`RETURN` 推进。工作流确定执行路径，模型调用提供节点所需的类型化结果。 |
| 持久化 | PostgreSQL 保存调用帧、等待位置和不可变候选。人工操作须绑定到当前等待、候选、修订和载荷摘要。确认交付对应实际预览的候选。 |
| 付费模型调用 | 先登记并提交调用预留，再发出供应商请求。回放使用已存结果，未知结果进入核对流程，已启动实例沿用原付款来源。 |

报告助手的文本与 Word 分区展示了这种约束。Word 分区在写作前就检查渲染插件绑定。用户确认时交付已保存的候选，确认本身不再调用模型或渲染器。文本模型生成的结果仍可能变化，指令路径和允许的资源受编译程序和冻结输入约束。[编译器](../src/orchpact/compiler.py) · [执行器](../src/orchpact/executor.py) · [指令实现](../src/orchpact/machine.py)

## CrewAI 与 V1 的执行分工

历史实现由 Orchpact 管理任务和账务，在团队工作项内构造 CrewAI 的 `Crew`、`Agent` 与 `Task`，并调用 `kickoff()`。独立 V1 的初始设计把报告助手、编译阶段的类型与影响检查、候选绑定、用户确认及幂等恢复列为首阶段目标。V1 的运行时依赖声明和机器入口显示，当前主线由 Orchpact 自己执行指令表。[历史适配器](https://github.com/orchpact/orchpact/blob/1d41b6fb8bf98e1c724c6e7c5e5103c51fc3e981/src/orchpact/adapters/crewai.py) · [V1 初始设计](https://github.com/orchpact/orchpact/blob/46e81c7/README.md) · [V1 依赖](../pyproject.toml)

从这些实现可以推断，直接执行指令表让画布、离线编译、审核等待和付费回执共用一个程序模型。所查提交记录说明了 V1 的目标与实现，移除 CrewAI 的具体决策过程未见单独记载。CrewAI 自身也有工作流状态和持久化能力。[CrewAI Flows](https://docs.crewai.com/en/concepts/flows)
