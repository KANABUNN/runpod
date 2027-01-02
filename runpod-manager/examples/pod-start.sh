#!/bin/sh
# Podの起動時に、日本語の作業環境と管理画面を復元して起動する例。
#
# 手元のPCのコンテナーで確かめたもので、実機では確かめていない。使う前に、次の3つを自分の環境の値に変える。
#   PERSISTENT  ボリュームのマウント先。Podの設定で確かめる
#   TEMPORARY   Podを停止すると消える、一時ディスクの上の場所
#   VOLUME_ID   準備のときに表示された識別番号。<マウント先>/setup/volume.json にも書いてある
#
# 起動するのは、デモの管理画面とJupyterLabだけ。会話AIにつなぐ画面にするときは、下の start の後に --mode gemma を
# 加える（0.4.0以降の版で使える）。その場合も、AIは自動では起動しない。
#
# 復元処理はボリュームの中にあり、ボリュームが接続されていないと呼べない。
# そのため、このファイルはボリュームの外に置き、呼べないときの理由をここで見分ける。
PERSISTENT=/workspace
TEMPORARY=/opt/ai
VOLUME_ID=0a1b-2c3d-4e5f

ENTRY=$PERSISTENT/setup/restore.sh
reason=
if [ ! -d "$PERSISTENT" ]; then
    reason='見つかりません。ボリュームが接続されていないか、PERSISTENT に書いた場所が違います。'
elif ! found=$(ls -A "$PERSISTENT" 2>/dev/null); then
    reason='読み取れません。権限か、ボリュームとの接続に問題があります。'
elif [ -z "$found" ]; then
    reason='空です。ボリュームが接続されていないか、復元用の一式をまだ入れていません。'
elif [ ! -e "$ENTRY" ]; then
    reason='復元の入口（setup/restore.sh）がありません。別のボリュームか、復元用の一式をまだ入れていないボリュームです。'
fi

if [ -z "$reason" ]; then
    sh "$ENTRY" start --persistent "$PERSISTENT" --temporary "$TEMPORARY" --volume-id "$VOLUME_ID"
else
    printf '\n中止しました。\n  失敗した工程  復元元の点検\n  原因          %s は、%s\n' "$PERSISTENT" "$reason"
    printf '  影響          何も書き込んでいません。新しく起動したものもありません。\n'
    printf '  次の操作      Podの設定で、ボリュームとマウント先を確かめてください。%s\n' \
        '同じ名前の空のフォルダーを作って進めないでください。'
fi

# 復元した画面は、上の処理が終わっても動き続ける。失敗したときも原因を読めるように、コンテナーは終わらせない。
# イメージに元からある起動処理（JupyterLabやSSHなど）を使う場合は、最後の行の代わりに、それを呼ぶ
printf '\nAIを終了しても、Podは動いたままで、料金がかかります。使い終わったら、Runpodのコンソールで停止してください。\n%s\n' \
    'Podを停止すると、JupyterLabで作ったファイルは消えます。残すものは、先に「ダウンロード」で手元に保存してください。'
exec sleep infinity
