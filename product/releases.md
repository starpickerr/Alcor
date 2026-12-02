# 插件版本与 DSH 兼容发布

本页记录 Alcor 的 DSH 兼容验收。版本、Tag 命名和发布流程沿用[工作区开发入口](../AGENTS.md)引用的 Git 规范。Alcor 主仓的产品包为 `@alcor/secretary`；Apple 日历与提醒事项、复旦 eLearning 和邮件在独立仓库维护，各自发布。

例如，Tag `secretary-v0.1.171` 对应插件版本 `0.1.171`，Release 标题为「Alcor 0.1.171 · DSH Desktop 0.2.2-rc.5」。标题中的 DSH 版本指已验证的官方宿主，不是插件版本的一部分。

DSH 更新后，先核对官方签名、版本与 app.asar 身份，再运行源码和归档检查、旧 Profile 升级、重启、业务数据及配置保留，以及插件被拦截时原生 DSH 可用检查。实际通过后才扩展精确 `engines.dsh` 与 `desktop-release.lock.json`，不得设置不受限范围或允许版本豁免。

复用[宿主兼容检查](tests/host-compatibility.test.mjs)和[升级检查](tests/upgrade-compatibility-check.py)。做包含秘书、Apple、eLearning、邮件的整套升级验证时，用 `ALCOR_CURRENT_ARTIFACTS` 指向本轮四个归档，`ALCOR_PREVIOUS_ARTIFACTS` 指向对应旧归档；其余程序与输出环境变量见[产品说明](README.md)。

仅因 DSH 更新而无需改包时，补充兼容验证记录；涉及接口适配或精确支持范围变更时，由受影响的插件各自发布新版本。不同平台的实际验证不能互相替代。

## DSH 原生版本卡

公开更新源只收录 Alcor、Apple 同步、邮件和 eLearning。安装包挂在各仓库的 GitHub Releases，`plugin-registry` 分支只保存 npm 版本元数据。信息通道不发布到这个分支；ChatGPT 订阅插件直接从上游 npm 安装和更新。

macOS Apple Silicon 用户在目标 DSH Profile 的 `.npmrc` 中设置下面这一行；其他 npm 包仍使用原有源：

```ini
@alcor:registry=https://raw.githubusercontent.com/starpickerr/Alcor/refs/heads/plugin-registry/macos-arm64/
```

Windows x64 使用同一个公开分支的独立端点：

```ini
@alcor:registry=https://raw.githubusercontent.com/starpickerr/Alcor/refs/heads/plugin-registry/windows-x64/
```

每个 Profile 只配置对应平台的一行。Apple 同步只在 macOS 上提供。用包名和精确版本从仓库安装，例如在 DSH「插件 → 添加插件」中输入 `@alcor/secretary@0.1.184`。已有 `file:` 安装需一次改为同包名的仓库安装，不先卸载。之后在插件详情的「版本」检查并手动更新；不接管 DSH 客户端自身的更新。未适配的平台不使用此索引。

新增版本：公开对应 GitHub Release 并核对附件后，将该 Release 的 API JSON 和**同一份归档**交给 [索引脚本](../scripts/product/index-public-release.py)（Python 3.11+）：`python3 scripts/product/index-public-release.py <registry checkout>/macos-arm64 <archive> <release.json>`。Windows 归档对应的索引目录是 `windows-x64`。核对差异只增加相应平台和包的版本，再推送 `plugin-registry` 分支。已上线的版本不替换字节。

原生升级验收：指定已通过签名校验的 `STELLA_CHECK_DESKTOP_APP`，执行 `python3 product/tests/registry_upgrade_check.py --pair <old.tgz> <new.tgz>`。可重复指定 `--pair`；[升级检查](tests/registry_upgrade_check.py)在临时 Profile 中实际点版本卡升级、重启及保留状态，不使用个人凭据。
