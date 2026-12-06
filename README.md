# CalcVoice — fx-9860GIIで歌声を合成する

CalcVoiceは、CASIO fx-9860GII（SH4版）を歌声シンセサイザーとして使うアドインです。電卓は楽譜から音程と発音を読み取り、歌声と伴奏の波形を少しずつ計算します。USBでつないだPCがその音を受け取り、スピーカーやヘッドホンで再生します。

電卓にはアドイン本体（`CVOICE.g1a`）と、演奏したい曲の楽譜（`.CV1`）を転送します。曲を替えるときに必要なのは楽譜だけです。電卓が手元にない場合も、同じ合成器をPC上で動かして音を聴けます。

## 電卓なしで試聴する

用意するのはC11対応のCコンパイラとMakeです。プロジェクトのルートで次を実行してください。

```sh
make render INPUT=demos/DAISY.CV1 OUTPUT=build-host/daisy.wav
```

生成された `build-host/daisy.wav` を音楽プレーヤーで開くと、「Daisy Bell」を聴けます。「千本桜」を試すには、入力を `demos/SENBON.CV1` に、出力を別のWAV名に替えます。演奏時間は実行時に表示されます。伴奏のある曲は、コマンドの末尾に `ACCOMPANIMENT=0` を付けると歌声だけを試聴できます。

「Ievan Polkka」中間部のスキャットは、初音ミク版で知られるフレーズをかなで歌う約16秒の独唱です。次のコマンドで1周分を試聴できます。

```sh
make render INPUT=demos/IEVAN.CV1 OUTPUT=build-host/ievan-polkka-scat.wav
```

「蛍の光」は、日本語の歌詞で1番を歌う48秒の独唱です。

```sh
make render INPUT=demos/HOTARU.CV1 OUTPUT=build-host/hotaru-no-hikari.wav
```

歌声の既定方式はフォルマント合成です。声帯の閉鎖を模したパルスを音高に合わせて繰り返し、音素ごとに中心周波数を変える3つの共鳴フィルターに通します。たとえば「あ」から「い」に移ると、音程を保ったまま第1フォルマントが下がり、第2フォルマントが上がります。摩擦音や破裂音にはノイズを使います。

同じ発音と音程で音色を聴き比べるには、次の2つのWAVを生成します。電卓で楽譜を演奏するときはフォルマント合成を使います。

```sh
make render INPUT=demos/SENBON.CV1 OUTPUT=build-host/senbon-formant.wav ACCOMPANIMENT=0
make render INPUT=demos/SENBON.CV1 OUTPUT=build-host/senbon-additive.wav ACCOMPANIMENT=0 VOICE_ENGINE=additive
```

## 実機で演奏する

必要な機材はSH4版のfx-9860GII、データ通信対応のUSB Mini-Bケーブル、音声を再生できるPCです。以下はArch Linuxのローカルデスクトップでの手順です。

### 1. PCの受信環境を用意する

USB受信にはlibusb、再生にはPortAudioを使います。Pythonのバージョンとパッケージはuvで揃えます。プロジェクトのルートで実行してください。

```sh
sudo pacman -S --needed uv libusb portaudio
uv sync --locked
```

一般ユーザーで電卓にアクセスできるよう、同梱のudevルールをインストールします。すでに電卓を接続している場合は、通信を終了してからケーブルを抜き差ししてください。

```sh
sudo install -m 0644 71-calcvoice.rules /etc/udev/rules.d/71-calcvoice.rules
sudo udevadm control --reload-rules
```

### 2. アドインをビルドして楽譜と一緒に転送する

ビルドにはfxSDK、SH向けのクロスコンパイラ、gint 2.10以降が必要です。ファイル転送にはCahuteの `p7` を使います。初めてこれらを使う場合は、各ツールの導入手順を参照してください。[fxSDKとgintの導入（GiteaPC）](https://www.planet-casio.com/Fr/forums/topic16614-1-giteapc-installer-et-mettre-a-jour-automatiquement-des-projets-gitea.html) · [CahuteのLinux向け導入手順](https://cahute.org/install-guides/linux.html)

```sh
make calculator
```

ルートに `CVOICE.g1a` が生成されます。電卓とPCをUSBで接続し、電卓で **DataTrans** を選びます。次の2行を順番に実行すると、アドインと楽譜が電卓のストレージ（`fls0`）のルートに入ります。転送が完了したらケーブルを一度外します。

```sh
p7 --no-exit send CVOICE.g1a
p7 --no-init send demos/DAISY.CV1
```

### 3. PCで受信を開始し、電卓で曲を選ぶ

1. PCで `uv run --locked python host/receiver.py` を実行し、接続待ちにします。
2. 電卓のメインメニューで **CVoice** を起動します。上下キーで曲を選び、**EXE** を押して楽譜を読み込みます。
3. 開始画面の `File:` で曲名を確認し、**もう一度EXEを押してからUSBケーブルを接続**します。PCに `Connected` が表示され、演奏が始まります。
4. 途中で止めるには、PCの受信を続けたまま電卓の **EXIT** を押します。PCに `END=yes` が表示されたらケーブルを外せます。

演奏中にPCでCtrl+Cを1回押すと、再生が止まり、受信は電卓から終了通知が届くまで続きます。実機での確認範囲や過去の測定条件は[検証記録](VALIDATION.md)を参照してください。

### 電卓のキー操作

| 目的 | 操作 |
| --- | --- |
| 別の曲を選ぶ | 開始画面で **F6**。一覧では上下キーで選択し、左右キーで長いファイル名をスクロールします。 |
| ループ再生する | 開始画面または演奏中に **F5** で切り替えます（初期値はOFF）。ONの間は同じ曲または確認音を繰り返します。OFFにすると現在の周回の最後で終了し、**EXIT** なら途中で停止します。 |
| 伴奏を入れる・消す | **F2**。伴奏を含む楽譜で使えます。 |
| 伴奏だけを聴く | **F4**。もう一度押すと同じ演奏位置で歌声が戻ります。 |
| USB接続を確認する | 開始前に **F3** で440 Hzの確認音を選び、**EXE** で開始します。楽譜がないときも使えます。楽譜を選択済みなら、開始前に **F1** で歌声に戻れます。 |

### WAVに録音する

受信プログラムの起動時に出力先を指定すると、電卓から届いた音声をWAVに保存します。ファイル名には新しい名前を指定してください。

```sh
uv run --locked python host/receiver.py --output capture.wav
```

録音だけなら `--no-play` を追加します。`--gain` はPCで聴く音量を調整するオプションです。WAVには受信時の音量が記録されます。

## 曲を作る・編集する

編集用の楽譜はJSONです。音符には音高（`note`）、四分音符を1とする長さ（`beats`）、発音を指定します。英語は音素の列（`phonemes`）、日本語は「か」「きゃ」のように音符に割り当てる読み（`kana`）を書けます。英語の記入例は[Daisy Bellの楽譜](songs/daisy_bell.json)、日本語の記入例は[かなの発音を試す楽譜](songs/japanese_diagnostic.json)にあります。

`uv sync --locked` でPython環境を用意し、編集したJSONを電卓用の `.CV1` に変換します。次はDaisy Bellを入力にした例です。

```sh
make song INPUT=songs/daisy_bell.json OUTPUT=build-host/MYSONG.CV1
make render INPUT=build-host/MYSONG.CV1 OUTPUT=build-host/mysong.wav
```

変換時に、生成したファイルのサイズ、歌声と伴奏のイベント数、テンポ、演奏時間が表示されます。試聴してから、電卓をDataTransにして `p7 send build-host/MYSONG.CV1` で転送してください。

単旋律のMusicXMLから取り込む場合は、音符と読みの対応表を用意します。JSONの項目、かなの指定方法、MusicXMLの変換例、電卓が読み込める楽譜の上限は[曲データの形式](SCORE_FORMAT.md)にまとめています。

## うまく動かないとき

| 症状 | 確認すること |
| --- | --- |
| 電卓に `No .CV1 files` と表示される | 楽譜を `fls0` のルートに転送したか確認します。ファイル名には半角英数字と拡張子 `.CV1` を使うと確実です。 |
| PCが接続待ちのまま | 電卓の開始画面でEXEを押したか確認します。受信プログラムを起動する代わりに `uv run --locked python host/receiver.py --list` を実行すると、電卓のUSBモードを確認できます。 |
| USBの権限エラー、または `busy` | 権限エラーならudevルールの設定と再接続を確認します。`busy` なら `p7`、`fxlink`、他の受信プログラムを終了します。 |
| 音声出力を開けない | `uv run --locked python -m sounddevice` で出力機器を調べ、受信プログラムに `--device 機器番号` を指定します。 |

## 開発とライセンス

電卓側の合成・操作・USB送信は [calculator/](calculator/)、PC側の受信・再生は [host/](host/) にあります。音声は8 kHz・16 bit・モノラルのPCMです。USB上のメッセージ形式は[通信仕様](PROTOCOL.md)を参照してください。ホスト側のテストは `make test` で実行できます。

ソースコードのライセンスは[MIT License](LICENSE)です。「千本桜」の楽曲・MusicXMLとその派生データはコードのMITライセンスの対象外です。楽曲の出典と編曲の根拠は[楽曲資料](songs/SOURCES.md)に記載しています。
