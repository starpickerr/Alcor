# 插件版本与 DSH 兼容发布

本页记录 Alcor 的 DSH 兼容验收。版本、Tag 命名和发布流程沿用[工作区开发入口](../AGENTS.md)引用的 Git 规范。Alcor 主仓的产品包为 `@alcor/secretary`；Apple 日历与提醒事项、复旦 eLearning 和邮件在独立仓库维护，各自发布。

例如，Tag `secretary-v0.1.171` 对应插件版本 `0.1.171`，Release 标题为「Alcor 0.1.171 · DSH Desktop 0.2.2-rc.5」。标题中的 DSH 版本指已验证的官方宿主，不是插件版本的一部分。

DSH 更新后，先核对官方签名、版本与 app.asar 身份，再运行源码和归档检查、旧 Profile 升级、重启、业务数据及配置保留，以及插件被拦截时原生 DSH 可用检查。实际通过后才扩展精确 `engines.dsh` 与 `desktop-release.lock.json`，不得设置不受限范围或允许版本豁免。

复用[宿主兼容检查](tests/host-compatibility.test.mjs)和[升级检查](tests/upgrade-compatibility-check.py)。做包含秘书、Apple、eLearning、邮件的整套升级验证时，用 `ALCOR_CURRENT_ARTIFACTS` 指向本轮四个归档，`ALCOR_PREVIOUS_ARTIFACTS` 指向对应旧归档；其余程序与输出环境变量见[产品说明](README.md)。

仅因 DSH 更新而无需改包时，补充兼容验证记录；涉及接口适配或精确支持范围变更时，由受影响的插件各自发布新版本。不同平台的实际验证不能互相替代。
