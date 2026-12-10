# imap-drafts

[English](README.md) · 简体中文 · [Deutsch](README.de.md)

把邮件写成数据，通过 IMAP 放进某个人的草稿箱，让这个人在自己的邮件客户端里阅读并发送。

我做这个是为了一件具体的事：帮学生从他们自己的大学邮箱发出几十封量身定制的实习申请。学生希望有人帮他们写信，但邮件必须从他们自己的地址发出，而我不想在聊天窗口里保管任何人的密码，也不想替别人点“发送”。IMAP `APPEND` 一次解决了这三个问题：邮件直接存进草稿箱，邮箱主人审阅，并且只有他们自己能发送。

它也打包成了一个 Claude Code skill（`SKILL.md`），这样 agent 每次都能运行同一套流程，不用每次重新教。

## 它能做什么

- 从一个 JSON 批次（收件人、主题、正文、附件）生成 `.eml` 文件
- 对整个批次做发送前检查：残留的占位符、空正文、重复的收件人、缺失的附件，以及德语邮件里是否有变音字母、是否没有用非正式的 `du`
- 默认是演练模式；加 `--go` 才会写入
- 带 `\Draft` 标记追加到草稿箱，草稿箱通过 SPECIAL-USE 属性识别，而不是猜文件夹名
- 把每封邮件取回来，并把 SHA-256 与发送的内容对比
- 跳过已经在“已发送”里的邮件，或者草稿箱里已有完全相同副本的邮件，所以重复运行同一个批次是安全的
- 只读的收件箱分拣（真人 / 退信 / 自动回复）
- 带会话线索的回复草稿，`To` 取自原邮件的 `Reply-To`/`From`，并带上 `In-Reply-To`/`References`

它刻意做不到的一件事：发送。工具里没有任何 SMTP 代码，测试套件会检查这一点始终成立。

## 安装

Python 3.9 或更高版本，只用标准库。

```bash
git clone https://github.com/yusongcao2004/imap-drafts.git
cd imap-drafts
python3 -m unittest discover -s tests
```

要把它当作 Claude Code skill 使用，把目录复制或软链接到 `~/.claude/skills/imap-drafts`。

## 使用

邮箱主人在自己的终端里保存一次密码：

```bash
security add-generic-password -a "owner@example.org" -s "imap-drafts" -w
```

然后：

```bash
# see folders and what was detected as Drafts / Sent
python3 scripts/imap_drafts.py folders owner@example.org

# build .eml files locally and read them
python3 scripts/imap_drafts.py build --spec examples/batch.json --out eml_demo

# dry run, then write
python3 scripts/imap_drafts.py put owner@example.org --eml-dir eml_demo
python3 scripts/imap_drafts.py put owner@example.org --eml-dir eml_demo --go

# later
python3 scripts/imap_drafts.py verify owner@example.org --eml-dir eml_demo
python3 scripts/imap_drafts.py scan   owner@example.org --days 7
python3 scripts/imap_drafts.py reply  owner@example.org examples/replies.json --go
```

有预设的域名：TUM、Gmail、GMX、web.de、Posteo、mailbox.org、iCloud。其他域名需要 `--host`。关闭了基本身份验证的 Microsoft 365 账户无法登录；那需要 OAuth2，而这个工具没有实现。

不在 macOS 上？用 `--password-cmd "pass show mail/owner@example.org"`（或者 `secret-tool`，或者 `op read`）代替钥匙串（Keychain）。

## 批次文件

```json
{
  "batch_id": "praktikum-2026-10",
  "sender_name": "Erika Mustermann",
  "sender_email": "erika.mustermann@mytum.de",
  "lang": "de",
  "items": [
    {
      "slug": "01_lehrstuhl",
      "to": "sekretariat@example-lehrstuhl.de",
      "subject": "Bewerbung um eine Ingenieurpraxis ab März 2027",
      "body": "Sehr geehrte Damen und Herren,\n\n...",
      "attachments": ["Lebenslauf.pdf"]
    }
  ]
}
```

`batch_id` 加上 `slug` 决定了 `Message-ID`，这就是同一个批次可以运行两次而不会产生重复的原因。

## 给想改造它的人的说明

`references/protocol.md` 里有细节：为什么 CRLF 很重要，SPECIAL-USE 文件夹识别是怎么工作的，“已发送”检查能看到什么、看不到什么，以及各邮件服务商的怪癖。`references/prompt.md` 是一份自成一体的说明，可以直接交给另一个 agent，或者一个从没碰过 IMAP 的同事。

即使把一切都重写，也有两个习惯值得保留：永远不要根据姓名规律拼出邮箱地址；为某个人做完工作后，删除对应的钥匙串条目。

## License

MIT.
