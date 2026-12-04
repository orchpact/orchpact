# 安全报告

通过 [项目维护者的安全报告邮箱](mailto:nfangxu@gmail.com) 私下报告疑似问题。说明受影响的提交或版本、相关的身份或数据边界，以及用合成数据得到的观察。将真实凭据、用户稿件、生产数据库和供应商原始回执留在受控环境。

验证问题时使用独立部署、临时 PostgreSQL 和本机模型替身。共享宿主在本机回环地址监听，作者和读者入口由不同主机名的 HTTPS 反向代理提供。运维只安装可信插件。备份数据库时配对保存其引用的模型密钥，恢复后检查成员权限和付费回执。[共享宿主部署](https://orchpact.github.io/docs/operations/) · [配对恢复](https://orchpact.github.io/docs/operations/#配对备份与恢复)
