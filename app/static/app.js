// AI Agent Hub web UI: auth, documents, chats and streamed, source-cited answers.
// Plain browser JavaScript, no build step. All text from the server is inserted with
// textContent, never innerHTML.
"use strict";

(function () {
  var $ = function (id) {
    return document.getElementById(id);
  };
  var state = {
    user: null,
    config: null,
    docs: [],
    chats: [],
    chatId: null,
    pollTimer: null,
    streaming: false,
  };

  // ---------- helpers ----------
  function readCookie(name) {
    var match = document.cookie.match(new RegExp("(?:^|; )" + name + "=([^;]*)"));
    return match ? decodeURIComponent(match[1]) : "";
  }

  function setStatus(text) {
    $("status").textContent = text || "";
  }

  function errorText(body, fallback) {
    if (!body) return fallback;
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail) && body.detail.length) {
      return body.detail
        .map(function (d) {
          var field = Array.isArray(d.loc) ? d.loc[d.loc.length - 1] : "";
          var msg = String(d.msg || "").replace(/^Value error, /, "");
          return field && field !== "body" ? field + ": " + msg : msg;
        })
        .join("; ");
    }
    return fallback;
  }

  async function api(path, options) {
    options = options || {};
    var method = options.method || "GET";
    var headers = { Accept: "application/json" };
    var body;
    if (method !== "GET") headers["X-CSRF-Token"] = readCookie("csrf_token");
    if (options.json !== undefined) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(options.json);
    } else if (options.form) {
      body = options.form;
    }
    var res = await fetch(path, {
      method: method,
      headers: headers,
      body: body,
      credentials: "same-origin",
    });
    var data = null;
    if (res.status !== 204) {
      try {
        data = await res.json();
      } catch (e) {
        data = null;
      }
    }
    if (res.status === 401 && !options.allow401) {
      showAuth();
    }
    return { ok: res.ok, status: res.status, data: data };
  }

  function formatSize(bytes) {
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
    return (bytes / (1024 * 1024)).toFixed(1) + " MB";
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  // ---------- theme & branding ----------
  function currentTheme() {
    var forced = document.documentElement.getAttribute("data-theme");
    if (forced) return forced;
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }

  function renderThemeToggle() {
    var dark = currentTheme() === "dark";
    var label = dark ? "Light mode" : "Dark mode";
    $("theme-toggle").setAttribute("aria-pressed", String(dark));
    $("theme-toggle").setAttribute("aria-label", "Switch to " + label.toLowerCase());
    $("theme-label").textContent = label;
  }

  $("theme-toggle").addEventListener("click", function () {
    var next = currentTheme() === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    try {
      localStorage.setItem("theme", next);
    } catch (e) {
      /* storage unavailable */
    }
    renderThemeToggle();
  });
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", renderThemeToggle);

  function onPrimary(hex) {
    var h = hex.replace("#", "");
    if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
    var rgb = [0, 2, 4].map(function (i) {
      var c = parseInt(h.substr(i, 2), 16) / 255;
      return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
    });
    var lum = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2];
    return lum > 0.18 ? "#0b1220" : "#ffffff";
  }

  function applyBrand(cfg) {
    var root = document.documentElement.style;
    root.setProperty("--brand-primary", cfg.brandPrimary);
    root.setProperty("--brand-on-primary", onPrimary(cfg.brandPrimary));
    root.setProperty("--brand-name", JSON.stringify(cfg.brandName));
    $("brand-name").textContent = cfg.brandName;
    document.title = cfg.brandName + " AI Agent Hub";
    if (cfg.brandLogoUrl) {
      $("brand-logo").src = cfg.brandLogoUrl;
      $("brand-logo").hidden = false;
      $("brand-mark").hidden = true;
    }
    $("model-chip").textContent = cfg.chatModel;
    $("upload-hint").textContent = ".md, .txt or .pdf \u00b7 up to " + cfg.maxUploadMB + " MB";
  }

  function renderLlmBanner(cfg) {
    var banner = $("llm-banner");
    var disabled = cfg.llm === "not_configured";
    if (cfg.llm === "ok") {
      banner.hidden = true;
    } else {
      banner.hidden = false;
      if (disabled) {
        $("llm-banner-title").textContent = "No language model configured.";
        $("llm-banner-text").textContent =
          " Set LLM_API_KEY (and LLM_BASE_URL for providers other than OpenAI) and restart " +
          "the app. Uploads and chat are disabled until then; answers are never made up.";
      } else {
        $("llm-banner-title").textContent = "The language model is not reachable.";
        $("llm-banner-text").textContent =
          " " + (cfg.llmDetail || "Check LLM_BASE_URL and LLM_API_KEY.") +
          " Answers will fail until this is fixed.";
      }
    }
    $("upload-input").disabled = disabled;
    $("ask-input").disabled = disabled;
    $("ask-send").disabled = disabled;
    $("dropzone").setAttribute("aria-disabled", String(disabled));
  }

  async function loadConfig() {
    var res = await api("/api/config");
    if (res.ok) {
      state.config = res.data;
      applyBrand(res.data);
      renderLlmBanner(res.data);
    }
  }

  // ---------- auth ----------
  function selectTab(which) {
    var login = which === "login";
    $("tab-login").setAttribute("aria-selected", String(login));
    $("tab-register").setAttribute("aria-selected", String(!login));
    $("tab-login").tabIndex = login ? 0 : -1;
    $("tab-register").tabIndex = login ? -1 : 0;
    $("login-form").hidden = !login;
    $("register-form").hidden = login;
  }

  $("tab-login").addEventListener("click", function () {
    selectTab("login");
  });
  $("tab-register").addEventListener("click", function () {
    selectTab("register");
  });
  document.querySelector(".tabs").addEventListener("keydown", function (e) {
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      var toRegister = $("tab-login").getAttribute("aria-selected") === "true";
      selectTab(toRegister ? "register" : "login");
      $(toRegister ? "tab-register" : "tab-login").focus();
    }
  });

  function showAuth() {
    state.user = null;
    stopPolling();
    $("app-view").hidden = true;
    $("auth-view").hidden = false;
    $("logout").hidden = true;
    $("user-chip").hidden = true;
  }

  function showApp(user) {
    state.user = user;
    $("auth-view").hidden = true;
    $("app-view").hidden = false;
    $("logout").hidden = false;
    $("user-chip").hidden = false;
    $("user-chip").textContent = user.display_name;
  }

  async function submitAuth(kind, form, errorBox) {
    errorBox.textContent = "";
    var fields = new FormData(form);
    var payload = { email: String(fields.get("email") || "").trim(), password: fields.get("password") };
    if (kind === "register") payload.display_name = String(fields.get("display_name") || "");
    form.querySelectorAll("input").forEach(function (i) {
      i.removeAttribute("aria-invalid");
    });
    var button = form.querySelector("button[type=submit]");
    button.disabled = true;
    var res = await api("/api/auth/" + kind, { method: "POST", json: payload, allow401: true });
    button.disabled = false;
    if (!res.ok) {
      errorBox.textContent = errorText(res.data, "Something went wrong");
      if (Array.isArray(res.data && res.data.detail)) {
        res.data.detail.forEach(function (d) {
          var name = Array.isArray(d.loc) ? d.loc[d.loc.length - 1] : "";
          var input = form.querySelector('[name="' + name + '"]');
          if (input) input.setAttribute("aria-invalid", "true");
        });
      }
      return;
    }
    form.reset();
    await enterApp(res.data.user);
  }

  $("login-form").addEventListener("submit", function (e) {
    e.preventDefault();
    submitAuth("login", e.target, $("login-error"));
  });
  $("register-form").addEventListener("submit", function (e) {
    e.preventDefault();
    submitAuth("register", e.target, $("register-error"));
  });

  $("logout").addEventListener("click", async function () {
    await api("/api/auth/logout", { method: "POST" });
    state.chatId = null;
    $("messages").replaceChildren();
    showAuth();
  });

  async function enterApp(user) {
    showApp(user);
    await Promise.all([loadDocs(), loadChats()]);
    if (state.chats.length) await openChat(state.chats[0].id);
    else renderConversation([]);
  }

  // ---------- documents ----------
  function stopPolling() {
    if (state.pollTimer) clearTimeout(state.pollTimer);
    state.pollTimer = null;
  }

  function schedulePoll() {
    stopPolling();
    var pending = state.docs.some(function (d) {
      return d.status === "queued" || d.status === "processing";
    });
    if (pending && state.user) state.pollTimer = setTimeout(loadDocs, 1500);
  }

  var STATUS_LABEL = { queued: "Queued", processing: "Processing", ready: "Ready", failed: "Failed" };

  function renderDocs() {
    var list = $("doc-list");
    list.replaceChildren();
    state.docs.forEach(function (doc) {
      var li = el("li", "doc");
      li.dataset.id = doc.id;
      li.dataset.status = doc.status;
      var title = el("span", "doc-title", doc.title);
      title.title = doc.filename;
      var del = el("button", "btn btn-icon", "Delete");
      del.type = "button";
      del.setAttribute("aria-label", "Delete " + doc.title);
      del.addEventListener("click", function () {
        deleteDoc(doc);
      });
      var meta = el("span", "doc-meta");
      var badge = el("span", "badge badge-" + doc.status, STATUS_LABEL[doc.status] || doc.status);
      badge.setAttribute("data-status", doc.status);
      meta.append(badge, el("span", "", formatSize(doc.size_bytes)));
      if (doc.status === "ready") meta.append(el("span", "", doc.chunk_count + " chunks"));
      li.append(title, del, meta);
      if (doc.status === "failed" && doc.error) li.append(el("span", "doc-error", doc.error));
      list.append(li);
    });
    $("doc-empty").hidden = state.docs.length > 0;
    $("doc-count").textContent = state.docs.length ? String(state.docs.length) : "";
  }

  async function loadDocs() {
    var res = await api("/api/documents");
    if (!res.ok) return;
    var wasPending = state.pollTimer !== null;
    state.docs = res.data;
    renderDocs();
    schedulePoll();
    if (wasPending && state.pollTimer === null) setStatus("All documents are indexed.");
  }

  async function uploadFile(file) {
    $("upload-error").textContent = "";
    if (!file) return;
    var max = state.config ? state.config.maxUploadMB * 1024 * 1024 : Infinity;
    if (file.size > max) {
      $("upload-error").textContent = "The file is larger than " + state.config.maxUploadMB + " MB";
      return;
    }
    var form = new FormData();
    form.append("file", file);
    setStatus("Uploading " + file.name + "…");
    var res = await api("/api/documents", { method: "POST", form: form });
    setStatus("");
    $("upload-input").value = "";
    if (!res.ok) {
      $("upload-error").textContent = errorText(res.data, "Upload failed");
      return;
    }
    setStatus("Uploaded " + res.data.title + ". Indexing…");
    await loadDocs();
  }

  $("upload-input").addEventListener("change", function (e) {
    uploadFile(e.target.files[0]);
  });
  var dz = $("dropzone");
  ["dragenter", "dragover"].forEach(function (name) {
    dz.addEventListener(name, function (e) {
      e.preventDefault();
      dz.classList.add("dragging");
    });
  });
  ["dragleave", "drop"].forEach(function (name) {
    dz.addEventListener(name, function () {
      dz.classList.remove("dragging");
    });
  });
  dz.addEventListener("drop", function (e) {
    e.preventDefault();
    if (!$("upload-input").disabled && e.dataTransfer.files.length) {
      uploadFile(e.dataTransfer.files[0]);
    }
  });

  async function deleteDoc(doc) {
    if (!window.confirm('Delete "' + doc.title + '"? Its passages will no longer be used.')) return;
    var res = await api("/api/documents/" + doc.id, { method: "DELETE" });
    if (res.ok || res.status === 404) {
      setStatus("Deleted " + doc.title + ".");
      await loadDocs();
    } else {
      setStatus(errorText(res.data, "Could not delete the document"));
    }
  }

  // ---------- chats ----------
  function renderChats() {
    var list = $("chat-list");
    list.replaceChildren();
    state.chats.forEach(function (chat) {
      var li = el("li", "chat-item");
      var open = el("button", "chat-link", chat.title);
      open.type = "button";
      open.setAttribute("aria-current", String(chat.id === state.chatId));
      open.addEventListener("click", function () {
        openChat(chat.id);
      });
      var del = el("button", "btn btn-icon", "Delete");
      del.type = "button";
      del.setAttribute("aria-label", "Delete chat " + chat.title);
      del.addEventListener("click", function () {
        deleteChat(chat);
      });
      li.append(open, del);
      list.append(li);
    });
    $("chat-empty").hidden = state.chats.length > 0;
  }

  async function loadChats() {
    var res = await api("/api/chat/sessions");
    if (res.ok) {
      state.chats = res.data;
      renderChats();
    }
  }

  async function openChat(id) {
    var res = await api("/api/chat/sessions/" + id);
    if (!res.ok) return;
    state.chatId = id;
    $("chat-title").textContent = res.data.title;
    renderChats();
    renderConversation(res.data.messages);
  }

  async function newChat() {
    var res = await api("/api/chat/sessions", { method: "POST", json: {} });
    if (!res.ok) return null;
    state.chatId = res.data.id;
    state.chats.unshift(res.data);
    $("chat-title").textContent = res.data.title;
    renderChats();
    renderConversation([]);
    return res.data.id;
  }

  $("new-chat").addEventListener("click", function () {
    newChat().then(function () {
      $("ask-input").focus();
    });
  });

  async function deleteChat(chat) {
    if (!window.confirm('Delete the chat "' + chat.title + '"?')) return;
    var res = await api("/api/chat/sessions/" + chat.id, { method: "DELETE" });
    if (!res.ok && res.status !== 404) return;
    state.chats = state.chats.filter(function (c) {
      return c.id !== chat.id;
    });
    if (state.chatId === chat.id) {
      state.chatId = null;
      $("chat-title").textContent = "Ask your documents";
      renderConversation([]);
    }
    renderChats();
  }

  // ---------- messages ----------
  function renderConversation(messages) {
    var list = $("messages");
    list.replaceChildren();
    messages.forEach(function (m) {
      var item = addMessage(m.role, m.content);
      if (m.role === "assistant" && m.sources) renderSources(item, m.sources);
    });
    $("welcome").hidden = messages.length > 0;
    list.scrollTop = list.scrollHeight;
  }

  function addMessage(role, text) {
    var li = el("li", "msg msg-" + role);
    li.dataset.role = role;
    var label = el("span", "visually-hidden", role === "user" ? "You said:" : "Assistant:");
    var body = el("div", "msg-body", text);
    li.append(label, body);
    $("messages").append(li);
    $("welcome").hidden = true;
    return li;
  }

  // "Title › Section"; a Markdown H1 that repeats the title is left out of the section path.
  function sourceLabel(s) {
    var parts = (s.heading || "").split(" > ").filter(Boolean);
    if (parts[0] === s.title) parts.shift();
    return parts.length ? s.title + " \u203a " + parts.join(" \u203a ") : s.title;
  }

  function renderSources(item, sources) {
    var shown = sources.filter(function (s) {
      return s.cited;
    });
    if (!shown.length) shown = sources;
    if (!shown.length) return;
    var wrap = el("div", "sources");
    wrap.setAttribute("role", "group");
    wrap.setAttribute("aria-label", "Sources");
    wrap.append(el("span", "sources-label", "Sources"));
    var detail = el("div", "source-detail");
    detail.hidden = true;
    detail.id = "src-" + Math.random().toString(36).slice(2);
    shown.forEach(function (s) {
      var chip = el("button", "source-chip");
      chip.type = "button";
      chip.dataset.documentId = s.document_id;
      chip.setAttribute("aria-expanded", "false");
      chip.setAttribute("aria-controls", detail.id);
      chip.append(el("span", "source-n", "[" + s.n + "]"), document.createTextNode(s.title));
      chip.title = sourceLabel(s);
      chip.addEventListener("click", function () {
        var open = chip.getAttribute("aria-expanded") === "true";
        wrap.querySelectorAll(".source-chip").forEach(function (c) {
          c.setAttribute("aria-expanded", "false");
        });
        if (open) {
          detail.hidden = true;
          return;
        }
        chip.setAttribute("aria-expanded", "true");
        detail.replaceChildren();
        var head = el("strong", "", sourceLabel(s));
        detail.append(head, el("div", "", s.snippet));
        detail.hidden = false;
      });
      wrap.append(chip);
    });
    item.append(wrap, detail);
  }

  function parseFrame(frame) {
    var event = "message";
    var data = [];
    frame.split("\n").forEach(function (line) {
      if (line.startsWith("event:")) event = line.slice(6).trim();
      else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
    });
    if (!data.length) return null;
    try {
      return { event: event, data: JSON.parse(data.join("\n")) };
    } catch (e) {
      return null;
    }
  }

  async function ask(question) {
    $("ask-error").textContent = "";
    if (!state.chatId && !(await newChat())) {
      $("ask-error").textContent = "Could not start a chat.";
      return;
    }
    var chatId = state.chatId;
    addMessage("user", question);
    var item = addMessage("assistant", "");
    var body = item.querySelector(".msg-body");
    body.classList.add("streaming");
    item.setAttribute("aria-busy", "true");
    state.streaming = true;
    $("ask-send").disabled = true;
    var list = $("messages");
    list.scrollTop = list.scrollHeight;

    try {
      var res = await fetch("/api/chat/sessions/" + chatId + "/messages", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "text/event-stream",
          "X-CSRF-Token": readCookie("csrf_token"),
        },
        body: JSON.stringify({ content: question }),
        credentials: "same-origin",
      });
      if (!res.ok) {
        var err = null;
        try {
          err = await res.json();
        } catch (e) {
          err = null;
        }
        if (res.status === 401) showAuth();
        throw new Error(errorText(err, "The request failed (HTTP " + res.status + ")"));
      }
      var reader = res.body.getReader();
      var decoder = new TextDecoder();
      var buffer = "";
      for (;;) {
        var step = await reader.read();
        if (step.done) break;
        buffer += decoder.decode(step.value, { stream: true });
        var cut;
        while ((cut = buffer.indexOf("\n\n")) >= 0) {
          var frame = parseFrame(buffer.slice(0, cut));
          buffer = buffer.slice(cut + 2);
          if (!frame) continue;
          if (frame.event === "token") {
            body.textContent += frame.data.t;
            list.scrollTop = list.scrollHeight;
          } else if (frame.event === "sources") {
            renderSources(item, frame.data);
          } else if (frame.event === "error") {
            throw new Error(frame.data.message);
          }
        }
      }
    } catch (e) {
      body.classList.add("error");
      body.textContent = (body.textContent ? body.textContent + "\n\n" : "") + e.message;
    } finally {
      body.classList.remove("streaming");
      item.removeAttribute("aria-busy");
      state.streaming = false;
      $("ask-send").disabled = state.config && state.config.llm === "not_configured";
      await loadChats();
      var chat = state.chats.find(function (c) {
        return c.id === chatId;
      });
      if (chat && state.chatId === chatId) $("chat-title").textContent = chat.title;
    }
  }

  $("ask-form").addEventListener("submit", function (e) {
    e.preventDefault();
    var input = $("ask-input");
    var question = input.value.trim();
    if (!question) {
      input.setAttribute("aria-invalid", "true");
      $("ask-error").textContent = "Type a question first.";
      return;
    }
    input.removeAttribute("aria-invalid");
    if (state.streaming) return;
    input.value = "";
    ask(question);
  });
  $("ask-input").addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      $("ask-form").requestSubmit();
    }
  });

  // ---------- boot ----------
  async function boot() {
    renderThemeToggle();
    await loadConfig();
    var me = await api("/api/auth/me", { allow401: true });
    if (me.ok) await enterApp(me.data);
    else showAuth();
    document.body.dataset.ready = "true";
  }

  boot();
})();
