# shellcheck shell=bash
# Часть раскладчика пакета: самотест, случаи фд: затравка по истории пакета.
# Подключает layout_parts.sh; сама по себе не запускается.

layout_selftest_history() {
  # ══ Ф-д: затравка по истории пакета — фд-а…фд-и ══
  # Стенд-пакет H — копия пакета с главами рядом и СВОИМ git: master — пакет
  # как есть поверх коммита-предка «ранее» с harness/ОПИСЬ.md (blob X) и пустым
  # harness/ПУСТО.md: история пакета — то, что достижимо из HEAD и тегов
  # (layout_history.LOG_ARGS). H2 — тот же пакет, но коммит с X лежит только в
  # ветке «страховка» и в refs/remotes/x/master: своё копии, не история пакета.
  # В H scripts/tg_send.sh — заглушка: любой
  # её зов оставляет метку «отправлено» двумя каталогами выше себя (у пакета —
  # $H, у разложенной копии — каталог стенда). Журнал вопроса и согласия пишет
  # проба в LOG_DIR стенда (<стенд>/log). Согласие дверь берёт у носителя слова
  # МАШИНЫ (owner_word.носитель), окружение он не слушает: в lib стенда-пакета H
  # носитель подменён — папка = LOG_DIR из install.conf стенда (как CARRIER_RUNNER
  # у test_layout_door). FD_BAD — беды сборки стендов: без истории случай был бы
  # зелен даром.
  FD_BAD=()
  H="$FB/H"; mkdir -p "$H"; cp -a "$HERE" "$H/harness"
  if [[ -d "$FB/A/UNIFIED" ]]; then cp -a "$FB/A/UNIFIED" "$H/UNIFIED"; else FD_BAD+=("стенд: глав рядом с пакетом нет — группа unified пуста"); fi
  printf '#!/bin/sh\nd=$(cd "$(dirname "$0")/../.." && pwd)\necho "$*" >> "$d/отправлено"\n' > "$H/harness/scripts/tg_send.sh"
  chmod 755 "$H/harness/scripts/tg_send.sh"
  cat >> "$H/harness/scripts/lib/owner_word.py" <<'EOF'


def носитель() -> Носитель:  # стенд самотеста раскладчика: слово владельца — в LOG_DIR стенда
    папка = Path(конф.из_файла(os.environ["HARNESS_INSTALL_CONF"])["LOG_DIR"])
    return Носитель(папка=папка, uid=None, паспорт={}, граница=папка.parent, окно_мин=60,
                    срок_кнопки_мин=15, ручки={})
EOF
  FD_X_TEXT='# опись, разложенная прежним кодом раскладки (стенд Ф-д)'
  FD_X=$(printf '%s\n' "$FD_X_TEXT" | git hash-object --stdin)
  FD_EMPTY=e69de29bb2d1d6434b8b29ae775ad8c2e48c5391
  H2="$FB/H2"; mkdir -p "$H2"; cp -a "$H/harness" "$H2/harness"
  if [[ -d "$H/UNIFIED" ]]; then cp -a "$H/UNIFIED" "$H2/UNIFIED"; fi
  fd_x_files() { printf '%s\n' "$FD_X_TEXT" > "$1/harness/ОПИСЬ.md" && : > "$1/harness/ПУСТО.md"; }
  { stand_git init -q "$H" && fd_x_files "$H" && stand_git -C "$H" add -A && stand_git -C "$H" commit -q -m ранее \
      && rm "$H/harness/ОПИСЬ.md" "$H/harness/ПУСТО.md" \
      && stand_git -C "$H" add -A && stand_git -C "$H" commit -q -m A; } >/dev/null 2>&1 || FD_BAD+=("стенд: репозиторий пакета H не собран")
  { stand_git init -q "$H2" && stand_git -C "$H2" add -A && stand_git -C "$H2" commit -q -m A \
      && stand_git -C "$H2" checkout -q -b страховка && fd_x_files "$H2" \
      && stand_git -C "$H2" add -A && stand_git -C "$H2" commit -q -m страховка \
      && stand_git -C "$H2" update-ref refs/remotes/x/master страховка \
      && stand_git -C "$H2" checkout -q -; } >/dev/null 2>&1 || FD_BAD+=("стенд: репозиторий пакета H2 не собран")
  for d in "$H" "$H2"; do
    [[ ! -e "$d/harness/ОПИСЬ.md" ]] || FD_BAD+=("стенд: harness/ОПИСЬ.md остался в рабочем дереве пакета $d")
  done
  fd_hist() {  # $1=репозиторий, дальше доводы выбора ссылок → строки --raw истории
    stand_git -C "$1" log --no-renames --raw --no-abbrev --format= "${@:2}" 2>/dev/null || true
  }
  grep -qF "$FD_X" <<<"$(fd_hist "$H" HEAD --tags)" || FD_BAD+=("стенд: blob X не виден в HEAD --tags пакета H")
  grep -qF "$FD_EMPTY" <<<"$(fd_hist "$H" HEAD --tags -- harness/ПУСТО.md)" || FD_BAD+=("стенд: пустого blob по harness/ПУСТО.md в истории H нет")
  ! grep -qF "$FD_X" <<<"$(fd_hist "$H2" HEAD --tags)" || FD_BAD+=("стенд: blob X виден в HEAD --tags пакета H2 — пара не различает своё копии")
  grep -qF "$FD_X" <<<"$(fd_hist "$H2" --branches)" || FD_BAD+=("стенд: blob X не виден в --branches пакета H2")
  grep -qF "$FD_X" <<<"$(fd_hist "$H2" --all)" || FD_BAD+=("стенд: blob X не виден и в --all пакета H2")
  # FD1 — проект после первой раскладки пакетом H (опись заведена) — образец случаев.
  FD1=$(fb_stand fd-base)
  fd1_rc=0; fd1_out=$(run_pkg "$H/harness" "$FD1" HARNESS_LAYOUT_PLAN_OUT="$FD1/план.tsv" 2>&1) || fd1_rc=$?
  [[ $fd1_rc -eq 0 ]] || FD_BAD+=("стенд: первая раскладка пакетом H — код $fd1_rc: $(tail -2 <<<"$fd1_out" | tr '\n' ' ')")
  [[ -f "$FD1/proj/.layout-manifest" ]] || FD_BAD+=("стенд: после первой раскладки H описи нет")
  rm -f "$FD1/отправлено" "$H/отправлено"
  fd_stand() {  # $1=имя → стенд с копией FD1 и harness/ОПИСЬ.md = X, если $2 == x
    local c
    c=$(fb_stand "$1" "$FD1/proj")
    [[ "${2:-}" != x ]] || printf '%s\n' "$FD_X_TEXT" > "$c/proj/harness/ОПИСЬ.md"
    printf '%s\n' "$c"
  }
  fd_question() {  # $1=стенд $2=ts, дальше пути → строка в <стенд>/log/раскладка-спрошено.jsonl
    mkdir -p "$1/log"
    python3 -c 'import json, sys; print(json.dumps({"ts": sys.argv[1], "пути": sys.argv[2:], "вопрос": "стенд"}, ensure_ascii=False))' \
      "$2" "${@:3}" >> "$1/log/раскладка-спрошено.jsonl"
  }
  fd_consent() {  # $1=стенд $2=ts $3=текст → запись диспетчера в <стенд>/log/confirmations.jsonl
    mkdir -p "$1/log"
    python3 -c 'import json, sys; print(json.dumps({"ts": sys.argv[1], "text": sys.argv[2], "message_id": "1", "kind": "any"}, ensure_ascii=False))' \
      "$2" "$3" >> "$1/log/confirmations.jsonl"
  }
  fd_blob() { git hash-object "$1" 2>/dev/null || echo нет; }
  fd_marked() {  # $1=журнал архива $2=путь $3=blob → беда, если «# по истории пакета:» не стоит перед «снят»
    local jl sl
    jl=$(grep -n -x -F "# по истории пакета: $2" "$1" 2>/dev/null | head -1 | cut -d: -f1 || true)
    sl=$(grep -n -x -F "$(printf 'снят\t%s\t-\t%s' "$3" "$2")" "$1" 2>/dev/null | head -1 | cut -d: -f1 || true)
    [[ -n "$jl" && -n "$sl" && "$jl" -lt "$sl" ]] \
      || printf 'в журнале нет пометки «# по истории пакета: %s» перед «снят» (строки %s / %s)\n' "$2" "${jl:-нет}" "${sl:-нет}"
    return 0
  }

  # фд-а) 1а: неизвестный harness/ОПИСЬ.md с blob X, X в коммите-предке HEAD
  #   → «по истории пакета снял бы 1: harness/ОПИСЬ.md; ждёт «да, убрать»», файл на
  #   месте, tg_send.sh не зван (§5: раскладка в канал не пишет). Ловит: раскладчик
  #   не передаёт двери --package-root; история не читается; снятие без вопроса;
  #   раскладка сама шлёт вопрос. Зелёным оставит: отправку мимо tg_send.sh
  #   (curl напрямую) — судит К16 по tg_out.
  C=$(fd_stand fd-a x); P="$C/proj"; bad=(${FD_BAD[@]+"${FD_BAD[@]}"})
  rc=0; out=$(run_pkg "$H/harness" "$C" 2>&1) || rc=$?
  FDA_C="$C"; FDA_OUT="$out"
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  collect < <(expect_texts "$out" "по истории пакета снял бы 1: harness/ОПИСЬ.md; ждёт «да, убрать»")
  collect < <(forbid_texts "$out" "снято по истории пакета")
  [[ "$(fd_blob "$P/harness/ОПИСЬ.md")" == "$FD_X" ]] || bad+=("harness/ОПИСЬ.md снят или изменён без вопроса")
  for f in "$C/отправлено" "$H/отправлено"; do
    [[ ! -e "$f" ]] || bad+=("раскладка звала tg_send.sh ($f): $(head -c 200 "$f" | tr '\n' ' ')")
  done
  case_result "фд-а)" "1: X в предке HEAD → «снял бы 1: harness/ОПИСЬ.md», файл на месте, tg_send.sh не зван" ${bad[@]+"${bad[@]}"}
  # 2. Пара: X только в ветке «страховка» и refs/remotes/x/master → «снял бы» нет,
  #   путь истории не знает — «чужих вне описи N». Ловит: --all или --branches
  #   вместо HEAD --tags (своё копии сочтено историей пакета).
  part_slot; ( ok_flag=1
  C=$(fd_stand fd-a2 x); P="$C/proj"; bad=(${FD_BAD[@]+"${FD_BAD[@]}"})
  rc=0; out=$(run_pkg "$H2/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  collect < <(forbid_texts "$out" "по истории пакета снял бы" "снято по истории пакета")
  collect < <(expect_texts "$out" "чужих вне описи " " — история пакета их не знает")
  [[ "$(fd_blob "$P/harness/ОПИСЬ.md")" == "$FD_X" ]] || bad+=("harness/ОПИСЬ.md снят или изменён")
  [[ ! -e "$C/отправлено" ]] || bad+=("раскладка звала tg_send.sh")
  case_result "фд-а)" "2: X только в ветке и refs/remotes → «снял бы» нет, «чужих вне описи» есть" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фд-б) 1б: тот же файл + 1 байт → «не наш по содержимому: harness/ОПИСЬ.md», в
  #   «снял бы» его нет, файл на месте. Ловит: «наш» по пути без сверки blob.
  #   Зелёным оставит: правку, вернувшую blob к одному из blob истории, — это и
  #   есть «наш» по договору.
  part_slot; ( ok_flag=1
  C=$(fd_stand fd-b x); P="$C/proj"; bad=(${FD_BAD[@]+"${FD_BAD[@]}"})
  printf 'x' >> "$P/harness/ОПИСЬ.md"; fd_b_blob=$(fd_blob "$P/harness/ОПИСЬ.md")
  rc=0; out=$(run_pkg "$H/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  collect < <(expect_texts "$out" "не наш по содержимому: harness/ОПИСЬ.md")
  line=$(grep -F "снял бы" <<<"$out" || true)
  [[ "$line" != *ОПИСЬ* ]] || bad+=("правленый harness/ОПИСЬ.md назван в «снял бы»: $line")
  [[ "$(fd_blob "$P/harness/ОПИСЬ.md")" == "$fd_b_blob" ]] || bad+=("правленый harness/ОПИСЬ.md снят или изменён")
  case_result "фд-б)" "X + 1 байт → «не наш по содержимому: harness/ОПИСЬ.md», не в «снял бы», на месте" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фд-в) 1в: пустой harness/ПУСТО.md, пустой blob в истории пакета по этому
  #   пути → путь не назван ни одной строкой (ни «снял бы», ни «не наш»), счёт
  #   «пустых вне описи N» есть (решение (д)). Ловит: пустой blob признан нашим;
  #   пустой — «не наш». Зелёным оставит: пустой, посчитанный «чужим», при другом
  #   пустом файле в проекте стенда — счёт «пустых» здесь не точный.
  part_slot; ( ok_flag=1
  C=$(fd_stand fd-v); P="$C/proj"; bad=(${FD_BAD[@]+"${FD_BAD[@]}"})
  : > "$P/harness/ПУСТО.md"
  rc=0; out=$(run_pkg "$H/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  collect < <(expect_texts "$out" "пустых вне описи " " — затравка их не судит")
  collect < <(forbid_texts "$out" "ПУСТО.md")
  [[ -f "$P/harness/ПУСТО.md" && ! -s "$P/harness/ПУСТО.md" ]] || bad+=("harness/ПУСТО.md снят или изменён")
  case_result "фд-в)" "пустой файл с пустым blob в истории → не назван, «пустых вне описи» есть, на месте" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фд-г) 1г: устаревшая опись. Стенд-пакет Hg: коммит 1 — scripts/f.sh = Fa,
  #   коммит 2 — Fb (пакет B), коммит 3 — без f.sh (пакет C). Проект: раскладка B
  #   (опись знает f.sh = Fb), затем f.sh перезаписан Fa («раскладка старым
  #   кодом»), затем раскладка C → «снято по истории пакета: scripts/f.sh», в
  #   files/ архива Fa, в журнале пометка и «снят <Fa>» (blob ДИСКА, Р8) до
  #   «готово». Ловит: ours= не дошёл до judge_extra (правлен здесь → оставлено);
  #   кандидат с blob описи (Fb) — дверь не снимет или Stop.
  #   Пара 1: f.sh перезаписан байтами вне истории → «оставлено 1: scripts/f.sh».
  #   Пара 2 (расх. 11): f.sh уже в секции «оставлено», диск снова Fa → снят.
  #   Зелёным оставит: снятие «правленого здесь» по blob ДРУГОГО пути истории —
  #   судят H5/DS9.
  part_slot; ( ok_flag=1
  Hg="$FB/Hg"; mkdir -p "$Hg"; cp -a "$H/harness" "$Hg/harness"
  if [[ -d "$H/UNIFIED" ]]; then cp -a "$H/UNIFIED" "$Hg/UNIFIED"; fi
  fd_f="$Hg/harness/scripts/f.sh"
  printf '#!/bin/sh\necho f версии A\n' > "$fd_f"; chmod 755 "$fd_f"; FD_FA=$(fd_blob "$fd_f")
  FD_FA_SAVED="$FB/f-a.sh"; cp -p "$fd_f" "$FD_FA_SAVED"
  FDG_BAD=(${FD_BAD[@]+"${FD_BAD[@]}"})
  { stand_git init -q "$Hg" && stand_git -C "$Hg" add -A && stand_git -C "$Hg" commit -q -m Fa \
      && printf '#!/bin/sh\necho f версии B\n' > "$fd_f" \
      && stand_git -C "$Hg" add -A && stand_git -C "$Hg" commit -q -m Fb; } >/dev/null 2>&1 || FDG_BAD+=("стенд: репозиторий пакета Hg не собран")
  FD_FB=$(fd_blob "$fd_f")
  for k in fd-g fd-g2 fd-g3; do
    c=$(fd_stand "$k")
    while IFS= read -r l; do [[ -n "$l" ]] && FDG_BAD+=("$k: $l"); done < <(set_conf_key "$c/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
    rc=0; out=$(run_pkg "$Hg/harness" "$c" 2>&1) || rc=$?
    [[ $rc -eq 0 ]] || FDG_BAD+=("стенд $k: раскладка B — код $rc: $(tail -2 <<<"$out" | tr '\n' ' ')")
    grep -q "^scripts/f.sh"$'\t'"$FD_FB"$'\t' <(manifest_body "$c/proj") || FDG_BAD+=("стенд $k: после B в описи нет scripts/f.sh = Fb")
  done
  FDG="$T/cases/fd-g"; FDG2="$T/cases/fd-g2"; FDG3="$T/cases/fd-g3"
  cp -p "$FD_FA_SAVED" "$FDG/proj/scripts/f.sh"
  printf '#!/bin/sh\necho f правлен здесь\n' > "$FDG2/proj/scripts/f.sh"; fd_fc=$(fd_blob "$FDG2/proj/scripts/f.sh")
  cp -p "$FDG2/proj/scripts/f.sh" "$FDG3/proj/scripts/f.sh"
  { rm -f "$fd_f" && stand_git -C "$Hg" add -A && stand_git -C "$Hg" commit -q -m C; } >/dev/null 2>&1 || FDG_BAD+=("стенд: коммит C пакета Hg не собран")
  grep -qF "$FD_FA" <<<"$(fd_hist "$Hg" HEAD --tags)" || FDG_BAD+=("стенд: Fa не виден в истории Hg")
  fd_g_removed() {  # $1=стенд $2=вывод $3=архивы «до» → беды строками
    local arch n_arch
    expect_texts "$2" "снято по истории пакета: scripts/f.sh"
    [[ ! -e "$1/proj/scripts/f.sh" ]] || echo "scripts/f.sh остался в проекте"
    arch=$(new_archive "$3" "$1")
    n_arch=$(grep -c . <<<"$arch" || true)
    if [[ "$n_arch" != 1 ]]; then
      echo "новых архивов $n_arch (ждали 1)"
    else
      [[ "$(fd_blob "$arch/files/scripts/f.sh")" == "$FD_FA" ]] || echo "в files/ архива нет scripts/f.sh с blob Fa"
      probe_tool journal "$arch/journal.tsv" scripts/f.sh "$FD_FA"
      fd_marked "$arch/journal.tsv" scripts/f.sh "$FD_FA"
    fi
    return 0
  }
  C="$FDG"; bad=(${FDG_BAD[@]+"${FDG_BAD[@]}"})
  before=$(archive_list "$C")
  rc=0; out=$(run_pkg "$Hg/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  collect < <(fd_g_removed "$C" "$out" "$before")
  case_result "фд-г)" "1: опись f.sh = Fb, диск Fa ∈ истории, пакет без f.sh → «снято по истории пакета: scripts/f.sh», архив Fa, «снят <Fa>» с пометкой" ${bad[@]+"${bad[@]}"}
  C="$FDG2"; bad=(${FDG_BAD[@]+"${FDG_BAD[@]}"})
  rc=0; out=$(run_pkg "$Hg/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  line=$(summary_line "$out")
  [[ "$(kept_part "$line")" == "оставлено 1: scripts/f.sh" ]] || bad+=("в сводке «$(kept_part "$line")», ждали «оставлено 1: scripts/f.sh»")
  collect < <(forbid_texts "$out" "снято по истории пакета")
  [[ "$(fd_blob "$C/proj/scripts/f.sh")" == "$fd_fc" ]] || bad+=("правленый здесь scripts/f.sh снят или изменён")
  case_result "фд-г)" "2: пара — диск вне истории → «оставлено 1: scripts/f.sh», файл на месте" ${bad[@]+"${bad[@]}"}
  C="$FDG3"; bad=(${FDG_BAD[@]+"${FDG_BAD[@]}"})
  rc=0; out=$(run_pkg "$Hg/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("стенд: раскладка C с правкой вне истории — код $rc")
  probe_tool kept "$C/proj" | grep -qF scripts/f.sh || bad+=("стенд: scripts/f.sh не попал в секцию «# оставлено» — второй пары нет")
  cp -p "$FD_FA_SAVED" "$C/proj/scripts/f.sh"
  before=$(archive_list "$C")
  rc=0; out=$(run_pkg "$Hg/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  collect < <(fd_g_removed "$C" "$out" "$before")
  case_result "фд-г)" "3: путь в секции «оставлено», диск снова Fa → снят по истории, архив Fa, «снят <Fa>» с пометкой" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фд-д) 1д: вопрос в журнале стенда называет harness/ОПИСЬ.md; согласие —
  #   1) «да, убрать» ПОСЛЕ вопроса → снят в архив (пометка, «снят X», «готово»);
  #   2) «да» (kind any) после вопроса → только назван, строка «вопрос … задан»;
  #   3) «да, убрать» ДО вопроса → только назван. Ловит: согласие не судится;
  #   «да» засчитано; время согласия не сравнивается с вопросом. Зелёным
  #   оставит: согласие старше 7 суток — судит H8.
  fd_q=$(date -Is -d '-2 hours'); fd_q_show=$(date -d "$fd_q" '+%Y-%m-%d %H:%M')
  fd_after=$(date -Is -d '-1 hours'); fd_before=$(date -Is -d '-3 hours')
  part_slot; ( ok_flag=1
  C=$(fd_stand fd-d1 x); P="$C/proj"; bad=(${FD_BAD[@]+"${FD_BAD[@]}"})
  fd_question "$C" "$fd_q" harness/ОПИСЬ.md; fd_consent "$C" "$fd_after" "да, убрать"
  before=$(archive_list "$C")
  rc=0; out=$(run_pkg "$H/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  collect < <(expect_texts "$out" "снято по истории пакета: harness/ОПИСЬ.md")
  [[ ! -e "$P/harness/ОПИСЬ.md" ]] || bad+=("harness/ОПИСЬ.md остался в проекте при согласии")
  arch=$(new_archive "$before" "$C"); n_arch=$(grep -c . <<<"$arch" || true)
  if [[ "$n_arch" != 1 ]]; then
    bad+=("новых архивов $n_arch (ждали 1)")
  else
    [[ "$(fd_blob "$arch/files/harness/ОПИСЬ.md")" == "$FD_X" ]] || bad+=("в files/ архива нет harness/ОПИСЬ.md с blob X — снят без копии")
    collect < <(probe_tool journal "$arch/journal.tsv" harness/ОПИСЬ.md "$FD_X")
    collect < <(fd_marked "$arch/journal.tsv" harness/ОПИСЬ.md "$FD_X")
  fi
  case_result "фд-д)" "1: «да, убрать» после вопроса → снят в архив с blob X, пометка и «снят» в журнале" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &
  part_slot; ( ok_flag=1
  for variant in да до; do
    C=$(fd_stand "fd-d-$variant" x); P="$C/proj"; bad=(${FD_BAD[@]+"${FD_BAD[@]}"})
    fd_question "$C" "$fd_q" harness/ОПИСЬ.md
    if [[ "$variant" == да ]]; then fd_consent "$C" "$fd_after" "да"; else fd_consent "$C" "$fd_before" "да, убрать"; fi
    rc=0; out=$(run_pkg "$H/harness" "$C" 2>&1) || rc=$?
    [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
    collect < <(expect_texts "$out" "по истории пакета снял бы 1: harness/ОПИСЬ.md; ждёт «да, убрать»" \
      "вопрос о затравке задан $fd_q_show, «да, убрать» после него нет")
    collect < <(forbid_texts "$out" "снято по истории пакета")
    [[ "$(fd_blob "$P/harness/ОПИСЬ.md")" == "$FD_X" ]] || bad+=("harness/ОПИСЬ.md снят без согласия")
    if [[ "$variant" == да ]]; then
      case_result "фд-д)" "2: «да» (any) после вопроса → только назван, файл на месте" ${bad[@]+"${bad[@]}"}
    else
      case_result "фд-д)" "3: «да, убрать» ДО вопроса → только назван, файл на месте" ${bad[@]+"${bad[@]}"}
    fi
  done
  part_end ) > "$PART_OUT" 2>&1 &

  # фд-е) пакет без .git (копия без истории) + неизвестный файл → «затравки нет:
  #   пакет без истории», код 0, «раскладка завершена», файл на месте. Ловит:
  #   отказ git роняет раскладку (set -e, код 1 → update.py откатит). Зелёным
  #   оставит: PKG_ROOT всегда $HERE/.. — здесь git всё равно откажет (К13).
  part_slot; ( ok_flag=1
  NG="$FB/NoGit"; mkdir -p "$NG"; cp -a "$H/harness" "$NG/harness"
  if [[ -d "$H/UNIFIED" ]]; then cp -a "$H/UNIFIED" "$NG/UNIFIED"; fi
  C=$(fd_stand fd-e x); P="$C/proj"; bad=(${FD_BAD[@]+"${FD_BAD[@]}"})
  ! git -C "$NG" rev-parse --show-toplevel >/dev/null 2>&1 || bad+=("стенд: копия без .git лежит внутри чужого репозитория")
  rc=0; out=$(run_pkg "$NG/harness" "$C" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  collect < <(expect_texts "$out" "затравки нет: пакет без истории" "раскладка завершена")
  [[ "$(fd_blob "$P/harness/ОПИСЬ.md")" == "$FD_X" ]] || bad+=("harness/ОПИСЬ.md снят или изменён")
  case_result "фд-е)" "пакет без .git → «затравки нет: пакет без истории», код 0, раскладка завершена, файл на месте" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фд-ж) расх. 6: вторая раскладка (фд-а): живые настройки (LIVE_SETTINGS) лежат
  #   побайтно равными blob истории и вне плана → ни одна не названа строкой
  #   затравки; «снял бы» — ровно 1 (ОПИСЬ.md). Ловит: запретный список не
  #   применён к затравке первым. Зелёным оставит: живую настройку, правленую
  #   владельцем (blob вне истории) и названную «не наш», — её судит H6.
  C="$FDA_C"; P="$C/proj"; out="$FDA_OUT"; bad=(${FD_BAD[@]+"${FD_BAD[@]}"})
  n_live=0
  for name in $LIVE_NAMES; do
    f="$P/harness/config/$name"
    [[ -f "$f" ]] || continue
    if grep -qF "$(fd_blob "$f")" <<<"$(fd_hist "$H" HEAD --tags -- "harness/config/$name")"; then
      n_live=$((n_live + 1))
      grep -q "^harness/config/$name"$'\t' <(manifest_body "$P") && bad+=("стенд: harness/config/$name в теле описи — он не «вне плана»")
      collect < <(forbid_texts "$out" "harness/config/$name")
    fi
  done
  (( n_live > 0 )) || bad+=("стенд: ни одна живая настройка проекта не равна blob истории — судить нечего")
  collect < <(expect_texts "$out" "по истории пакета снял бы 1: harness/ОПИСЬ.md")
  case_result "фд-ж)" "живые настройки ($n_live) равны blob истории и вне плана → не названы; «снял бы 1»" ${bad[@]+"${bad[@]}"}

  # фд-з) режим отката: прямой B (архив прямого), затем неизвестный наш
  #   harness/ОПИСЬ.md + вопрос + «да, убрать», затем откат пакетом H (история
  #   есть) → «затравки нет: режим отката», файл на месте. Ловит: затравка
  #   считается и снимает в откате. Зелёным оставит: откат, вернувший снятое по
  #   затравке прямым прогоном, — судит UZ5.
  part_slot; ( ok_flag=1
  C=$(fd_stand fd-z); P="$C/proj"; bad=(${FD_BAD[@]+"${FD_BAD[@]}"})
  collect < <(set_conf_key "$C/harness.conf" LAYOUT_REMOVE_MAX_PERCENT 100)
  FWD="$C/копии/раскладка/стенд-20261024-000000-7"; RB="$FWD-откат"
  rc=0; out=$(run_pkg "$FB/B/harness" "$C" HARNESS_LAYOUT_ARCHIVE="$FWD" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("стенд: прямой B — код $rc: $(tail -2 <<<"$out" | tr '\n' ' ')")
  [[ -f "$FWD/journal.tsv" ]] || bad+=("стенд: журнала прямого $FWD/journal.tsv нет — откатывать нечего")
  printf '%s\n' "$FD_X_TEXT" > "$P/harness/ОПИСЬ.md"
  fd_question "$C" "$fd_q" harness/ОПИСЬ.md; fd_consent "$C" "$fd_after" "да, убрать"
  rc=0; out=$(run_pkg "$H/harness" "$C" HARNESS_LAYOUT_ARCHIVE="$RB" -- --откат "$FWD" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("откат: код $rc (ждали 0): $(tail -2 <<<"$out" | tr '\n' ' ')")
  collect < <(rollback_header "$RB" "$FWD")
  collect < <(expect_texts "$out" "затравки нет: режим отката")
  collect < <(forbid_texts "$out" "снято по истории пакета" "по истории пакета снял бы")
  [[ "$(fd_blob "$P/harness/ОПИСЬ.md")" == "$FD_X" ]] || bad+=("harness/ОПИСЬ.md снят в откате")
  case_result "фд-з)" "откат пакетом с историей + согласие → «затравки нет: режим отката», файл на месте" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &

  # фд-и) таблица ⊇ правила раскладки: для КАЖДОЙ записи плана двери (план
  #   первой раскладки H и раскладки Hs — публичная сборка, главы в
  #   sluzhebnoe/UNIFIED) project_path(источник от корня пакета) == назначение.
  #   Таблица — $HERE/config, модуль — $HERE/scripts/lib (то, что судим). Записей
  #   > 0 по каждому плану. Ловит: таблица отстала от раскладки (новая группа,
  #   перенос глав). Зелёным оставит: обратное направление — «harness/<p>»
  #   приписывает «наш» и путям, куда раскладка не клала (risk_flags контракта).
  cat > "$FB/fd_table.py" <<'PY'
import os, sys
from pathlib import Path

here = sys.argv[1]
sys.path.insert(0, os.path.join(here, "scripts", "lib"))
try:
    import layout_history as history
    rules = history.load_rules(os.path.join(here, "config", "layout-history-paths.yaml"))
except Exception as error:  # проба судит, а не падает: отсутствие модуля — беда случая
    print(f"модуль истории или таблица не загрузились: {type(error).__name__}: {error}")
    sys.exit(0)
for plan, root in zip(sys.argv[2::2], sys.argv[3::2]):
    root = os.path.realpath(root)
    records = [r for r in Path(plan).read_bytes().decode("utf-8").split("\0") if r] if Path(plan).is_file() else []
    if not records:
        print(f"план {plan}: записей 0 — таблицу судить не с чем")
        continue
    wrong = []
    for record in records:
        group, src, dest = record.split("\t")
        rel = os.path.relpath(os.path.realpath(src), root)
        if rel.startswith("..") and os.path.basename(src) == "process-library.json":
            rel = "harness/config/process-library.json"  # результат слияния замера во временном каталоге раскладки
        if rel.startswith(".."):
            wrong.append(f"{src}: источник вне корня пакета")
            continue
        got = history.project_path(rel, rules)
        if got != dest:
            wrong.append(f"{rel} → {got!r}, раскладка кладёт в {dest}")
    if wrong:
        print(f"план {plan}: расхождений {len(wrong)} из {len(records)}: " + "; ".join(wrong[:4]))
PY
  part_slot; ( ok_flag=1
  Hs="$FB/Hs"; mkdir -p "$Hs/sluzhebnoe"; cp -a "$H/harness" "$Hs/harness"
  if [[ -d "$H/UNIFIED" ]]; then cp -a "$H/UNIFIED" "$Hs/sluzhebnoe/UNIFIED"; fi
  C=$(fd_stand fd-i); bad=(${FD_BAD[@]+"${FD_BAD[@]}"})
  rc=0; out=$(run_pkg "$Hs/harness" "$C" HARNESS_LAYOUT_PLAN_OUT="$C/план.tsv" 2>&1) || rc=$?
  [[ $rc -eq 0 ]] || bad+=("стенд: раскладка публичной сборки — код $rc: $(tail -2 <<<"$out" | tr '\n' ' ')")
  n_sl=$(tr '\0' '\n' < "$C/план.tsv" 2>/dev/null | grep -c 'sluzhebnoe/UNIFIED/' || true)
  (( n_sl > 0 )) || bad+=("стенд: в плане публичной сборки нет источников sluzhebnoe/UNIFIED/ — перенос глав не судится")
  collect < <(PYTHONDONTWRITEBYTECODE=1 python3 -B "$FB/fd_table.py" "$HERE" "$FD1/план.tsv" "$H" "$C/план.tsv" "$Hs")
  case_result "фд-и)" "таблица перевода ⊇ плана раскладки (пакет и публичная сборка, глав sluzhebnoe $n_sl)" ${bad[@]+"${bad[@]}"}
  part_end ) > "$PART_OUT" 2>&1 &
}
