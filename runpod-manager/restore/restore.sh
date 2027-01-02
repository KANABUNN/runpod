#!/bin/sh
# 日本語環境と統合管理画面を復元して起動する、Linux（Pod）用の入口。
#
#   sh <永続領域>/setup/restore.sh start --persistent <永続領域> --temporary <一時領域> --volume-id <識別番号>
#
# 本体（restore.pyz）には Python 3.12 以上が必要なため、次の順に探す。
#   1. コンテナーに入っているPython
#   2. 一時領域に復元済みのPython（版を作り直すことがある start と check、長くかかる model では使わない）
#   3. 復元用の一式に入っているPython。作業用の場所（mktemp が作る、ふつうは /tmp の中）に展開し、終わったら消す
# 3 は、点検だけの check でも同じ。書き込むのは作業用の場所だけで、永続領域と一時領域には書き込まない。
# 実行権限を付けられない場所でも動くよう、sh に渡して使う。

# 使い方： stopped 工程 原因 次の操作
stopped() {
    printf '\n中止しました。\n'
    printf '  失敗した工程  %s\n  原因          %s\n' "$1" "$2"
    printf '  影響          永続領域には、何も書き込んでいません。新しく起動したものもありません。\n'
    printf '  次の操作      %s\n' "$3"
    return 1
}

# 使い方： option 項目の名前 引数... 　指定された項目の値を返す
option() {
    name=$1
    shift
    while [ $# -gt 0 ]; do
        case $1 in
            "$name") printf '%s' "${2-}"; return ;;
            "$name="*) printf '%s' "${1#*=}"; return ;;
        esac
        shift
    done
}

# 使い方： intact 版 ファイル フォルダー 　そのフォルダーにあるファイルが、版の一覧表と一致するか
intact() {
    list=$releases/$1/checksums.txt
    (cd -- "$3" && grep -- "  $2\$" "$list" | sha256sum -c -) >/dev/null 2>&1
}

# 使い方： complete 版 　準備が完了していて、本体が壊れていないか
complete() {
    tail -n 1 -- "$releases/$1/checksums.txt" 2>/dev/null | grep -q '^# end [0-9]' &&
        intact "$1" restore.pyz "$releases/$1"
}

find_release() {
    wanted=$(option --release "$@")
    if [ -n "$wanted" ] && complete "$wanted"; then
        printf '%s' "$wanted"
        return
    fi
    ls -1 -- "$releases" 2>/dev/null | grep -E '^[0-9]{4}-[0-9A-Za-z.+-]+$' | sort -r |
        while read -r found; do
            if complete "$found"; then
                printf '%s' "$found"
                break
            fi
        done
}

# 版が古い、または標準の部品が欠けているPythonは使わない
works() {
    "$1" -I "$program" --help >/dev/null 2>&1
}

find_python() {
    for found in python3 python3.14 python3.13 python3.12; do
        if command -v "$found" >/dev/null 2>&1 && works "$found"; then
            command -v "$found"
            return
        fi
    done
    # 操作は、項目の後ろに書かれることもある
    for word in "$@"; do
        case $word in
            start | check | model) return ;;
        esac
    done
    for found in "$(option --temporary "$@")"/versions/*/installed.json; do
        found=${found%/*}/python/bin/python3
        if [ -x "$found" ] && works "$found"; then
            printf '%s' "$found"
            return
        fi
    done
}

# 読み終えてから動かすため、処理をすべて関数に入れておく。途中でこのファイルが入れ替わっても混ざらない
main() {
    setup=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd) || return 1
    entry=$setup/restore.sh
    # 版のフォルダーにある、同じ内容の控えを使ったとき
    [ -d "$setup/releases" ] || setup=${setup%/releases/*}
    releases=$setup/releases
    release=$(find_release "$@")
    if [ -z "$release" ]; then
        stopped '版の選択' "$releases に、準備が完了していて壊れていない版がありません。" \
            '数分待ってから、もう一度実行してください。変わらない場合は、手元のPCで復元用の一式を準備し直してください。'
        return
    fi
    program=$releases/$release/restore.pyz
    python=$(find_python "$@")
    if [ -z "$python" ]; then
        archive=python-linux-x86_64.tar.gz
        if ! work=$(mktemp -d); then
            stopped '復元に使うPythonの用意' '作業用のフォルダーを作れません。' '空き容量を確かめて、もう一度実行してください。'
            return
        fi
        # Ctrl+C などで止まっても、展開したものを残さない。場所が分からなければ、何も消さずに止まる
        trap 'rm -rf -- "${work:?}"' EXIT
        trap 'exit 130' HUP INT TERM
        printf '%s、作業用の場所（%s）に展開して使います。終わったら消します。\n' \
            'Python 3.12 以上が見つからないため、復元用の一式に入っているPythonを' "$work"
        if ! cp -- "$releases/$release/$archive" "$work/" || ! intact "$release" "$archive" "$work"; then
            stopped '復元に使うPythonの用意' "$releases/$release/$archive がないか、壊れています。" \
                '数分待ってから、もう一度実行してください。変わらない場合は、手元のPCで復元用の一式を準備し直してください。'
            return
        fi
        python=$work/python/bin/python3
        if ! tar -xzf "$work/$archive" -C "$work" || ! works "$python"; then
            stopped '復元に使うPythonの用意' '一式に入っているPythonを動かせません。空き容量が足りないか、対応していない環境です。' \
                '作業用の場所に200 MB以上の空きがあるかを確かめてください。対応しているのは、glibc 2.28以上のLinux（x86_64）です。'
            return
        fi
    fi
    "$python" -I "$program" "$@" --entry "$entry"
}

main "$@"
exit
