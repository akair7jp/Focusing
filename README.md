# Focusing

Discord のステータスに勉強・作業の状態と経過時間を表示する Windows アプリです。
休憩・離席、勉強⇄休憩のサイクル自動切替、履歴・合計時間、メモ欄に対応しています。

## 使い方

1. [Releases](../../releases) から `Focusing.exe` をダウンロードして起動します（Python 不要）。
2. Discord デスクトップアプリを起動し、設定 → アクティビティのプライバシーで共有をオンにします。
3. [Discord Developer Portal](https://discord.com/developers/applications) でアプリケーションを作成し、その Application ID を Focusing の「Application ID」欄に入力します。
4. 内容・詳細を入れて「開始」を押すと、Discord に「内容-詳細」と経過時間が表示されます。

設定・履歴・メモは `%APPDATA%\Focusing\config.json` に保存され、バージョンアップしても引き継がれます。

## ゲーム時間への加算

勉強・作業中だけ、同じ名前の待機プロセスが起動します。Discord の設定 → ゲームとアプリ → 追加で、勉強・作業中に「Focusing」を登録しておくと、その時間だけゲーム時間として数えられます（データ&プライバシーの「データを使用してDiscord体験をパーソナライズ」をオンにしてください）。

## ビルド

`main` への push、または `v*` タグで GitHub Actions が Windows 版 `Focusing.exe` を自動ビルドします。タグの場合は Release にも添付されます。

ローカルでビルドする場合:

```
pip install pyinstaller pillow
python assets/make_icon.py
python assets/make_sound.py
pyinstaller --onefile --windowed --name Focusing --icon assets/icon.ico --add-data "switch.wav;." --version-file version_info.txt focusing.py
```

切替音は自作チャイム音（`assets/make_sound.py` で生成）が同梱されます。`Focusing.exe` と同じフォルダに `switch.mp3` を置くと、そちらが優先されます。

## 利用規約・プライバシーポリシー

- サービス利用規約: https://muse.ai/s/focusing-li-yong-gui-yue-cq6xvjzn1fnc/kpGW3_IxYBjd1sG0p7Pr_cwNFl6R6pa46hcLhPNmuf0#terms
- プライバシーポリシー: https://muse.ai/s/focusing-puraibasiporisi-xnxd6xvjxaxmxlxvzxb/ycGQQ9CONHR7CjJ91O9rL4LrjQd7dZJTYOpPJF4QKHI#privacy

## Code signing policy

Free code signing provided by [SignPath.io](https://about.signpath.io), certificate by [SignPath Foundation](https://signpath.org).

- Committers and reviewers: [akair7jp](https://github.com/akair7jp)
- Approvers: [akair7jp](https://github.com/akair7jp)

This program will not transfer any information to other networked systems unless specifically requested by the user or the person installing or operating it. Settings, history, and memos are stored only on the user's PC (`%APPDATA%\Focusing`). The only network communication is with the Discord desktop app running on the same PC (local IPC), as requested by the user.

## アンインストール

`Focusing.exe` を削除し、設定も消す場合は `%APPDATA%\Focusing` フォルダを削除してください。

## ライセンス

MIT License（[LICENSE](LICENSE) を参照）
