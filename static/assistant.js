/* 0-cost Turkish Voice & Text Finance Assistant (Web & iPhone Safari PWA) */
(function () {
  'use strict';

  var bootEl = document.getElementById('assistant-bootstrap');
  if (!bootEl) return;
  var cfg = {};
  try { cfg = JSON.parse(bootEl.textContent || '{}'); } catch (e) { cfg = {}; }

  var chatEl = document.getElementById('assistant-chat');
  var formEl = document.getElementById('assistant-form');
  var inputEl = document.getElementById('assistant-input');
  var micBtn = document.getElementById('assistant-mic-btn');
  var sendBtn = document.getElementById('assistant-send-btn');
  var autoChk = document.getElementById('assistant-auto-commit');
  var voiceStatusEl = document.getElementById('assistant-voice-status');
  var voiceTextEl = document.getElementById('assistant-voice-text');
  var voiceStopBtn = document.getElementById('assistant-voice-stop');
  var hintEl = document.getElementById('assistant-speech-hint');

  var accounts = Array.isArray(window.__FPU_ASSISTANT_ACCOUNTS) ? window.__FPU_ASSISTANT_ACCOUNTS : [];
  var expenseCats = cfg.expenseCategories || ['Market', 'Yemek', 'Akaryakıt', 'Ulaşım', 'Faturalar', 'Kira', 'Sağlık', 'Alışveriş', 'Eğlence', 'Eğitim', 'Borç', 'Genel'];
  var incomeCats = cfg.incomeCategories || ['Maaş', 'Ek Gelir', 'Gelen Transfer', 'İade', 'Yatırım Geliri', 'Genel'];

  // Persist Auto-Commit toggle preference
  try {
    if (localStorage.getItem('fpu_assistant_auto') === '1') {
      autoChk.checked = true;
    }
    autoChk.addEventListener('change', function () {
      try { localStorage.setItem('fpu_assistant_auto', autoChk.checked ? '1' : '0'); } catch (e) {}
    });
  } catch (e) {}

  function csrfHeaders() {
    var h = { 'Content-Type': 'application/json', 'Accept': 'application/json' };
    var meta = document.querySelector('meta[name="csrf-token"]');
    if (meta && meta.content) h['X-CSRFToken'] = meta.content;
    return h;
  }

  function scrollChat() {
    if (chatEl) chatEl.scrollTop = chatEl.scrollHeight;
  }

  function appendUserBubble(text) {
    var row = document.createElement('div');
    row.className = 'flex justify-end';
    var bubble = document.createElement('div');
    bubble.className = 'bg-green-600 text-white rounded-2xl px-3.5 py-2.5 text-sm max-w-[85%] shadow whitespace-pre-wrap';
    bubble.textContent = text;
    row.appendChild(bubble);
    chatEl.appendChild(row);
    scrollChat();
  }

  function appendBotContainer() {
    var row = document.createElement('div');
    row.className = 'flex items-start gap-2.5';
    var avatar = document.createElement('div');
    avatar.className = 'w-8 h-8 rounded-full bg-emerald-600 text-white flex items-center justify-center text-sm font-bold shrink-0';
    avatar.textContent = '₺';
    var bubble = document.createElement('div');
    bubble.className = 'bg-gray-900/70 border border-gray-700 rounded-2xl px-3.5 py-2.5 text-sm text-gray-200 max-w-[92%] w-full space-y-2.5';
    row.appendChild(avatar);
    row.appendChild(bubble);
    chatEl.appendChild(row);
    scrollChat();
    return bubble;
  }

  function appendUndoButton(container, txnIds) {
    if (!Array.isArray(txnIds) || !txnIds.length) return;
    var wrap = document.createElement('div');
    wrap.className = 'flex items-center gap-2 pt-1';
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'text-xs px-3 py-1.5 rounded-lg bg-red-600/90 hover:bg-red-600 text-white font-semibold transition';
    btn.textContent = '↩️ Geri Al';
    btn.addEventListener('click', function () {
      btn.disabled = true;
      btn.textContent = 'Geri alınıyor...';
      fetch(cfg.undoUrl, {
        method: 'POST',
        headers: csrfHeaders(),
        body: JSON.stringify({ transaction_ids: txnIds })
      })
        .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
        .then(function (res) {
          if (res.ok && res.d.ok) {
            wrap.textContent = '';
            var undone = document.createElement('span');
            undone.className = 'text-xs text-yellow-300';
            undone.textContent = res.d.reply || 'Kayıt geri alındı.';
            wrap.appendChild(undone);
            if (window.showToast) window.showToast('Kayıt geri alındı.', 'warning', 3000);
          } else {
            btn.disabled = false;
            btn.textContent = '↩️ Geri Al';
            if (window.showToast) window.showToast((res.d && res.d.error) || 'Geri alınamadı.', 'error', 3500);
          }
        })
        .catch(function () {
          btn.disabled = false;
          btn.textContent = '↩️ Geri Al';
        });
    });
    wrap.appendChild(btn);
    container.appendChild(wrap);
  }

  function buildOption(val, label, selected) {
    var o = document.createElement('option');
    o.value = String(val);
    o.textContent = label;
    if (selected) o.selected = true;
    return o;
  }

  function fmtTL(val) {
    return Number(val || 0).toLocaleString('tr-TR', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + ' ₺';
  }

  function renderDeleteCards(container, matches) {
    var checkboxes = [];
    var listWrap = document.createElement('div');
    listWrap.className = 'space-y-2';

    matches.forEach(function (m, idx) {
      var row = document.createElement('label');
      row.className = 'flex items-start gap-2.5 bg-gray-800 border border-red-600/40 rounded-xl p-3 cursor-pointer hover:border-red-500/70 transition';

      var chk = document.createElement('input');
      chk.type = 'checkbox';
      chk.value = String(m.id);
      chk.checked = (matches.length === 1 || idx === 0);
      chk.className = 'mt-1 rounded bg-gray-900 border-gray-600 accent-red-500';
      checkboxes.push(chk);
      row.appendChild(chk);

      var info = document.createElement('div');
      info.className = 'flex-1 min-w-0';
      var topLine = document.createElement('div');
      topLine.className = 'flex items-center justify-between gap-2';
      var titleEl = document.createElement('span');
      titleEl.className = 'font-semibold text-white text-xs sm:text-sm truncate';
      titleEl.textContent = m.category + (m.description ? (' · ' + m.description) : '');
      var amtEl = document.createElement('span');
      amtEl.className = 'font-bold text-xs sm:text-sm whitespace-nowrap ' + (m.type === 'income' ? 'text-green-400' : 'text-red-400');
      amtEl.textContent = (m.type === 'income' ? '+' : '-') + fmtTL(m.amount);
      topLine.appendChild(titleEl);
      topLine.appendChild(amtEl);

      var subLine = document.createElement('p');
      subLine.className = 'text-[11px] text-gray-400 mt-0.5';
      subLine.textContent = (m.date_tr || m.date || '') + (m.account_name ? (' · ' + m.account_name) : '');

      info.appendChild(topLine);
      info.appendChild(subLine);
      row.appendChild(info);
      listWrap.appendChild(row);
    });
    container.appendChild(listWrap);

    var actions = document.createElement('div');
    actions.className = 'flex flex-wrap items-center gap-2 pt-1';

    var delBtn = document.createElement('button');
    delBtn.type = 'button';
    delBtn.className = 'px-4 py-2 rounded-xl bg-red-600 hover:bg-red-700 text-white text-xs font-semibold transition shadow';
    delBtn.textContent = matches.length === 1 ? '🗑️ Onayla ve Sil' : '🗑️ Seçileni Sil';

    var cancelBtn = document.createElement('button');
    cancelBtn.type = 'button';
    cancelBtn.className = 'px-3 py-2 rounded-xl bg-gray-700 hover:bg-gray-600 text-gray-200 text-xs transition';
    cancelBtn.textContent = 'Vazgeç';

    cancelBtn.addEventListener('click', function () {
      actions.textContent = '';
      var note = document.createElement('span');
      note.className = 'text-xs text-gray-400';
      note.textContent = 'Silme iptal edildi.';
      actions.appendChild(note);
    });

    delBtn.addEventListener('click', function () {
      var selectedIds = checkboxes
        .filter(function (c) { return c.checked; })
        .map(function (c) { return Number(c.value); })
        .filter(function (n) { return !isNaN(n) && n > 0; });
      if (!selectedIds.length) {
        if (window.showToast) window.showToast('Silmek için en az bir kayıt seç.', 'warning', 3000);
        return;
      }
      delBtn.disabled = true;
      delBtn.textContent = 'Siliniyor...';
      fetch(cfg.deleteUrl || '/api/assistant/delete', {
        method: 'POST',
        headers: csrfHeaders(),
        body: JSON.stringify({ transaction_ids: selectedIds })
      })
        .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
        .then(function (res) {
          if (res.ok && res.d && res.d.ok) {
            listWrap.classList.add('opacity-50', 'pointer-events-none');
            actions.textContent = '';
            var okMsg = document.createElement('p');
            okMsg.className = 'text-xs sm:text-sm text-green-300 font-medium whitespace-pre-wrap';
            okMsg.textContent = res.d.reply || '🗑️ Kayıt silindi.';
            actions.appendChild(okMsg);
            if (window.showToast) window.showToast('Kayıt silindi ve bakiye güncellendi!', 'success', 3200);
          } else {
            delBtn.disabled = false;
            delBtn.textContent = matches.length === 1 ? '🗑️ Onayla ve Sil' : '🗑️ Seçileni Sil';
            if (window.showToast) window.showToast((res.d && res.d.error) || 'Silinemedi.', 'error', 3500);
          }
        })
        .catch(function () {
          delBtn.disabled = false;
          delBtn.textContent = matches.length === 1 ? '🗑️ Onayla ve Sil' : '🗑️ Seçileni Sil';
          if (window.showToast) window.showToast('Bağlantı hatası.', 'error', 3500);
        });
    });

    actions.appendChild(delBtn);
    actions.appendChild(cancelBtn);
    container.appendChild(actions);
    scrollChat();
  }

  function renderPreviewCards(container, items, serverAccounts) {
    if (Array.isArray(serverAccounts) && serverAccounts.length) {
      accounts = serverAccounts;
    }
    var cardStates = [];

    items.forEach(function (item) {
      var card = document.createElement('div');
      card.className = 'bg-gray-800 border border-gray-700 rounded-xl p-3 space-y-2.5';

      var row1 = document.createElement('div');
      row1.className = 'grid grid-cols-1 sm:grid-cols-3 gap-2';

      // Type select
      var typeSel = document.createElement('select');
      typeSel.className = 'w-full bg-gray-900 border border-gray-600 rounded-lg p-2 text-xs text-white';
      typeSel.appendChild(buildOption('expense', '📉 Gider', item.type === 'expense'));
      typeSel.appendChild(buildOption('income', '📈 Gelir', item.type === 'income'));
      if (accounts.length >= 2) {
        typeSel.appendChild(buildOption('transfer', '⇄ Transfer', item.type === 'transfer'));
      }

      // Amount input
      var amtInp = document.createElement('input');
      amtInp.type = 'number';
      amtInp.inputMode = 'decimal';
      amtInp.step = '0.01';
      amtInp.min = '0.01';
      amtInp.value = item.amount != null ? Number(item.amount).toFixed(2) : '';
      amtInp.placeholder = 'Tutar (₺)';
      amtInp.className = 'w-full bg-gray-900 border border-gray-600 rounded-lg p-2 text-xs text-white font-semibold';

      // Category select/input
      var catSel = document.createElement('select');
      catSel.className = 'w-full bg-gray-900 border border-gray-600 rounded-lg p-2 text-xs text-white';
      function populateCats(t, current) {
        catSel.textContent = '';
        if (t === 'transfer') {
          catSel.appendChild(buildOption('Transfer', 'Transfer', true));
          return;
        }
        var pool = t === 'income' ? incomeCats.slice() : expenseCats.slice();
        if (current && pool.indexOf(current) === -1) pool.unshift(current);
        pool.forEach(function (c) {
          catSel.appendChild(buildOption(c, c, c === current));
        });
      }
      populateCats(item.type, item.category);

      row1.appendChild(typeSel);
      row1.appendChild(amtInp);
      row1.appendChild(catSel);
      card.appendChild(row1);

      var row2 = document.createElement('div');
      row2.className = 'grid grid-cols-1 sm:grid-cols-2 gap-2';

      // Account select
      var accSel = document.createElement('select');
      accSel.className = 'w-full bg-gray-900 border border-gray-600 rounded-lg p-2 text-xs text-white';
      accounts.forEach(function (a) {
        accSel.appendChild(buildOption(a.id, a.name, a.id === item.account_id));
      });

      // Date input
      var dateInp = document.createElement('input');
      dateInp.type = 'date';
      dateInp.value = item.date || '';
      dateInp.className = 'w-full bg-gray-900 border border-gray-600 rounded-lg p-2 text-xs text-white';

      row2.appendChild(accSel);
      row2.appendChild(dateInp);
      card.appendChild(row2);

      // Optional target account select for transfer
      var toAccWrap = document.createElement('div');
      toAccWrap.className = item.type === 'transfer' ? '' : 'hidden';
      var toAccSel = document.createElement('select');
      toAccSel.className = 'w-full bg-gray-900 border border-gray-600 rounded-lg p-2 text-xs text-white';
      accounts.forEach(function (a) {
        toAccSel.appendChild(buildOption(a.id, 'Hedef: ' + a.name, a.id === item.to_account_id));
      });
      toAccWrap.appendChild(toAccSel);
      card.appendChild(toAccWrap);

      typeSel.addEventListener('change', function () {
        var t = typeSel.value;
        populateCats(t, t === 'income' ? 'Ek Gelir' : (t === 'transfer' ? 'Transfer' : 'Genel'));
        toAccWrap.classList.toggle('hidden', t !== 'transfer');
      });

      // Description input
      var descInp = document.createElement('input');
      descInp.type = 'text';
      descInp.value = item.description || '';
      descInp.placeholder = 'Açıklama';
      descInp.className = 'w-full bg-gray-900 border border-gray-600 rounded-lg p-2 text-xs text-white';
      card.appendChild(descInp);

      container.appendChild(card);
      cardStates.push({
        typeSel: typeSel,
        amtInp: amtInp,
        catSel: catSel,
        accSel: accSel,
        toAccSel: toAccSel,
        dateInp: dateInp,
        descInp: descInp
      });
    });

    var actions = document.createElement('div');
    actions.className = 'flex flex-wrap items-center gap-2 pt-1';

    var saveBtn = document.createElement('button');
    saveBtn.type = 'button';
    saveBtn.className = 'px-4 py-2 rounded-xl bg-green-600 hover:bg-green-700 text-white text-xs font-semibold transition shadow';
    saveBtn.textContent = items.length > 1 ? ('✅ Tümünü Kaydet (' + items.length + ')') : '✅ Onayla ve Kaydet';

    var cancelBtn = document.createElement('button');
    cancelBtn.type = 'button';
    cancelBtn.className = 'px-3 py-2 rounded-xl bg-gray-700 hover:bg-gray-600 text-gray-200 text-xs transition';
    cancelBtn.textContent = 'Vazgeç';

    cancelBtn.addEventListener('click', function () {
      actions.textContent = '';
      var note = document.createElement('span');
      note.className = 'text-xs text-gray-400';
      note.textContent = 'İptal edildi.';
      actions.appendChild(note);
    });

    saveBtn.addEventListener('click', function () {
      var payload = cardStates.map(function (st) {
        return {
          type: st.typeSel.value,
          amount: st.amtInp.value,
          category: st.catSel.value,
          account_id: st.accSel.value,
          to_account_id: st.typeSel.value === 'transfer' ? st.toAccSel.value : undefined,
          date: st.dateInp.value,
          description: st.descInp.value
        };
      });
      saveBtn.disabled = true;
      saveBtn.textContent = 'Kaydediliyor...';
      fetch(cfg.commitUrl, {
        method: 'POST',
        headers: csrfHeaders(),
        body: JSON.stringify({ items: payload })
      })
        .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
        .then(function (res) {
          if (res.ok && res.d.ok) {
            actions.textContent = '';
            var okMsg = document.createElement('p');
            okMsg.className = 'text-xs sm:text-sm text-green-300 font-medium';
            okMsg.textContent = res.d.reply || '✅ Kaydedildi.';
            actions.appendChild(okMsg);
            appendUndoButton(container, res.d.transaction_ids);
            if (window.showToast) window.showToast('Hareket kaydedildi!', 'success', 3000);
          } else {
            saveBtn.disabled = false;
            saveBtn.textContent = '✅ Onayla ve Kaydet';
            if (window.showToast) window.showToast((res.d && res.d.error) || 'Kaydedilemedi.', 'error', 3500);
          }
        })
        .catch(function () {
          saveBtn.disabled = false;
          saveBtn.textContent = '✅ Onayla ve Kaydet';
          if (window.showToast) window.showToast('Bağlantı hatası.', 'error', 3500);
        });
    });

    actions.appendChild(saveBtn);
    actions.appendChild(cancelBtn);
    container.appendChild(actions);
    scrollChat();
  }

  function sendCommand(rawText) {
    var text = (rawText || '').trim();
    if (!text) return;
    appendUserBubble(text);
    inputEl.value = '';
    sendBtn.disabled = true;

    var botBubble = appendBotContainer();
    var thinking = document.createElement('p');
    thinking.className = 'text-xs text-gray-400';
    thinking.textContent = 'Analiz ediliyor…';
    botBubble.appendChild(thinking);

    fetch(cfg.parseUrl, {
      method: 'POST',
      headers: csrfHeaders(),
      body: JSON.stringify({ text: text, auto_commit: !!autoChk.checked })
    })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        botBubble.textContent = '';
        if (!res.ok || !res.d || !res.d.ok) {
          var errP = document.createElement('p');
          errP.className = 'text-sm text-red-300';
          errP.textContent = (res.d && res.d.error) || 'Komut işlenemedi.';
          botBubble.appendChild(errP);
          return;
        }
        var d = res.d;
        var replyP = document.createElement('p');
        replyP.className = 'text-sm whitespace-pre-wrap leading-relaxed ' + (d.committed ? 'text-green-300 font-medium' : 'text-gray-100');
        replyP.textContent = d.reply || '';
        botBubble.appendChild(replyP);

        if (d.mode === 'delete') {
          if (d.deleted) {
            if (window.showToast) window.showToast('Kayıt silindi ve bakiye güncellendi!', 'success', 3200);
          } else if (Array.isArray(d.matches) && d.matches.length) {
            renderDeleteCards(botBubble, d.matches);
          }
        } else if (d.committed) {
          appendUndoButton(botBubble, d.transaction_ids);
          if (window.showToast) window.showToast('Otomatik kaydedildi!', 'success', 3000);
        } else if (d.mode === 'transaction' && Array.isArray(d.items) && d.items.length) {
          renderPreviewCards(botBubble, d.items, d.accounts);
        }
        scrollChat();
      })
      .catch(function () {
        botBubble.textContent = '';
        var errP = document.createElement('p');
        errP.className = 'text-sm text-red-300';
        errP.textContent = 'Bağlantı kurulamadı. Lütfen tekrar deneyin.';
        botBubble.appendChild(errP);
      })
      .finally(function () {
        sendBtn.disabled = false;
      });
  }

  formEl.addEventListener('submit', function (e) {
    e.preventDefault();
    sendCommand(inputEl.value);
  });

  document.querySelectorAll('.assistant-chip').forEach(function (chip) {
    chip.addEventListener('click', function () {
      var sample = chip.getAttribute('data-sample') || '';
      if (sample) sendCommand(sample);
    });
  });

  // --- Browser Native Web Speech API (0 TL, tr-TR, iPhone Safari + Chrome + Edge) ---
  var SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  var recognition = null;
  var isListening = false;
  var finalTranscript = '';

  function setListeningUi(active) {
    isListening = active;
    if (voiceStatusEl) voiceStatusEl.classList.toggle('hidden', !active);
    if (micBtn) {
      micBtn.classList.toggle('bg-red-600', active);
      micBtn.classList.toggle('hover:bg-red-700', active);
      micBtn.classList.toggle('bg-emerald-600', !active);
      micBtn.classList.toggle('hover:bg-emerald-500', !active);
      micBtn.textContent = active ? '⏹' : '🎙️';
    }
  }

  if (!SpeechRecognition) {
    if (micBtn) {
      micBtn.addEventListener('click', function () {
        inputEl.focus();
        if (window.showToast) {
          window.showToast('Bu tarayıcıda canlı mikrofon desteklenmiyor — telefon klavyesindeki mikrofonu veya yazıyı kullanabilirsin.', 'warning', 4500);
        }
      });
    }
    if (hintEl) {
      hintEl.textContent = 'Not: Bu tarayıcı doğrudan ses tanımayı desteklemiyor; klavyedeki mikrofon tuşuyla dikte edebilir veya doğrudan yazabilirsin.';
    }
  } else {
    micBtn.addEventListener('click', function () {
      if (isListening && recognition) {
        try { recognition.stop(); } catch (e) {}
        return;
      }
      finalTranscript = '';
      recognition = new SpeechRecognition();
      recognition.lang = 'tr-TR';
      recognition.interimResults = true;
      recognition.maxAlternatives = 1;
      recognition.continuous = false;

      recognition.onstart = function () {
        setListeningUi(true);
        if (voiceTextEl) voiceTextEl.textContent = '🎙️ Dinliyorum… Şimdi konuşabilirsin.';
      };

      recognition.onresult = function (event) {
        var interim = '';
        for (var i = event.resultIndex; i < event.results.length; i++) {
          var part = event.results[i][0].transcript;
          if (event.results[i].isFinal) {
            finalTranscript += part + ' ';
          } else {
            interim += part;
          }
        }
        var live = (finalTranscript + interim).trim();
        inputEl.value = live;
        if (voiceTextEl && live) voiceTextEl.textContent = '🎙️ "' + live + '"';
      };

      recognition.onerror = function (event) {
        setListeningUi(false);
        var msg = 'Ses alınamadı, tekrar dene.';
        if (event && event.error === 'not-allowed') {
          msg = 'Mikrofon izni verilmedi. Tarayıcı ayarlarından mikrofon izni açabilir veya yazabilirsin.';
        } else if (event && event.error === 'no-speech') {
          msg = 'Ses duyulmadı. Mikrofona basıp tekrar konuşabilirsin.';
        }
        if (window.showToast) window.showToast(msg, 'warning', 4000);
      };

      recognition.onend = function () {
        setListeningUi(false);
        var spoken = (finalTranscript || inputEl.value || '').trim();
        if (spoken) {
          sendCommand(spoken);
        }
      };

      try {
        recognition.start();
      } catch (e) {
        setListeningUi(false);
        if (window.showToast) window.showToast('Mikrofon başlatılamadı.', 'error', 3000);
      }
    });

    if (voiceStopBtn) {
      voiceStopBtn.addEventListener('click', function () {
        if (recognition) {
          try { recognition.stop(); } catch (e) {}
        }
      });
    }
  }
})();
