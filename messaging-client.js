(() => {
  const maxMessageLength = 4000;

  window.openMessagingApp = function openMessagingApp({ workspace: dialogBody, closeWorkspace }) {
    let active = true;
    let authMode = "register";
    let user = null;
    let contacts = [];
    let requests = [];
    let selectedContact = null;
    let currentView = "messages";
    let socket = null;
    let reconnectTimer = 0;
    const notificationTimers = new Map();
    const unreadCounts = new Map();

    dialogBody.innerHTML = `
      <div class="connect-app">
        <header class="connect-topbar">
          <div class="connect-brand"><span class="connect-brand-mark" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M5 5.5h14v10H11l-4.5 3v-3H5z" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8"/></svg></span></div>
          <label class="connect-search">
            <span aria-hidden="true">⌕</span>
            <input id="connect-search" type="search" placeholder="Search chats and contacts" aria-label="Search chats and contacts">
          </label>
          <div class="connect-top-tools">
            <span class="connect-status" id="connect-status" role="status">Sign in to connect</span>
            <span class="connect-account-name" id="connect-account-name" hidden></span>
            <button class="connect-quiet-button" id="connect-signout" type="button" hidden>Sign out</button>
            <button class="connect-close" id="connect-close" type="button" aria-label="Close messaging">×</button>
          </div>
        </header>
        <div class="connect-notifications" id="connect-notifications" role="region" aria-label="New message notifications" aria-live="polite"></div>
        <div class="connect-commandbar">
          <button class="connect-new-chat" id="connect-new-chat" type="button"><span aria-hidden="true">＋</span> New chat</button>
          <nav class="connect-nav" aria-label="Messaging views">
            <button type="button" data-connect-view="messages" aria-current="page">Private chat</button>
            <button type="button" data-connect-view="contacts">Contacts</button>
          </nav>
          <span class="connect-command-context" id="connect-command-context">Private chat</span>
        </div>
        <section class="connect-auth" id="connect-auth">
          <div class="connect-auth-card">
            <h2 id="connect-auth-title">Create your account</h2>
            <p>Use your account to message your contacts.</p>
            <form class="connect-auth-form" id="connect-auth-form">
              <label class="connect-label">Username<input id="connect-username" name="username" required minlength="3" maxlength="24" pattern="[A-Za-z0-9_]+" autocomplete="username" placeholder="your_name"></label>
              <label class="connect-label">Password<input id="connect-password" name="password" required minlength="12" maxlength="256" type="password" autocomplete="new-password" placeholder="At least 12 characters"></label>
              <p class="connect-form-status" id="connect-auth-error" role="status" aria-live="polite"></p>
              <button class="connect-primary" id="connect-auth-submit" type="submit">Create account</button>
            </form>
            <button class="connect-auth-switch" id="connect-auth-switch" type="button">Already have an account? Sign in</button>
          </div>
        </section>
        <div class="connect-workspace" id="connect-workspace" hidden>
          <nav class="connect-app-rail" aria-label="Chat navigation">
            <button type="button" data-connect-view="messages" aria-label="Private chat" aria-current="page" title="Private chat"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 5h14v11H9l-4 3V5Z"/><path d="M8 9h8M8 12h5"/></svg></button>
            <button type="button" data-connect-view="contacts" aria-label="People" title="People"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="9" cy="8" r="3"/><path d="M3.5 19v-1.5a5.5 5.5 0 0 1 11 0V19h-11ZM16 5.5a3 3 0 0 1 0 5.8M17 13a4.5 4.5 0 0 1 3.5 4.4V19h-3"/></svg></button>
          </nav>
          <aside class="connect-sidebar" aria-label="Contacts and messages">
            <div class="connect-sidebar-account">
              <span class="connect-avatar" id="connect-account-avatar" aria-hidden="true">?</span>
              <span class="connect-account-meta"><strong id="connect-sidebar-username"></strong><span>Private network account</span></span>
            </div>
            <p class="connect-list-heading">Start a private chat</p>
            <form class="connect-add-form" id="connect-add-form">
              <input id="connect-add-username" name="username" required minlength="3" maxlength="24" pattern="[A-Za-z0-9_]+" placeholder="Add by username" aria-label="Username to add">
              <button type="submit">Add</button>
            </form>
            <p class="connect-add-status" id="connect-add-status" role="status" aria-live="polite"></p>
            <p class="connect-list-heading">Requests</p>
            <div class="connect-requests" id="connect-requests"></div>
            <div class="connect-sidebar-bottom">
              <span>Connected</span>
              <button type="button" id="connect-sidebar-signout">Sign out</button>
            </div>
          </aside>
          <section class="connect-people-pane" aria-label="Conversations">
            <header class="connect-people-header">
              <h2 id="connect-contact-heading">Messages</h2>
              <span id="connect-contact-count"></span>
            </header>
            <div class="connect-contact-list" id="connect-contact-list"></div>
          </section>
          <main class="connect-main">
            <section class="connect-empty" id="connect-empty">
              <span class="connect-empty-icon" aria-hidden="true">✉</span>
              <h2>Choose someone to message</h2>
              <p>Add people by username. Messages are saved on this server and appear here when you return.</p>
            </section>
            <section class="connect-chat" id="connect-chat" hidden>
              <header class="connect-chat-header">
                <span class="connect-avatar" id="connect-chat-avatar" aria-hidden="true">?</span>
                <span class="connect-chat-name"><strong id="connect-chat-name"></strong><span id="connect-chat-presence">Checking availability…</span></span>
              </header>
              <div class="connect-message-list" id="connect-message-list" aria-live="polite"></div>
              <form class="connect-compose" id="connect-compose">
                <textarea id="connect-message-input" rows="1" maxlength="${maxMessageLength}" placeholder="Write a message" aria-label="Write a message" required></textarea>
                <button type="submit">Send</button>
              </form>
            </section>
            <section class="connect-directory" id="connect-directory" hidden>
              <h2>Your contacts</h2>
              <div class="connect-directory-list" id="connect-directory-list"></div>
            </section>
          </main>
        </div>
      </div>`;

    const authPanel = dialogBody.querySelector("#connect-auth");
    const authForm = dialogBody.querySelector("#connect-auth-form");
    const authError = dialogBody.querySelector("#connect-auth-error");
    const authTitle = dialogBody.querySelector("#connect-auth-title");
    const authSubmit = dialogBody.querySelector("#connect-auth-submit");
    const authSwitch = dialogBody.querySelector("#connect-auth-switch");
    const passwordInput = dialogBody.querySelector("#connect-password");
    const workspace = dialogBody.querySelector("#connect-workspace");
    const statusLabel = dialogBody.querySelector("#connect-status");
    const messageList = dialogBody.querySelector("#connect-message-list");
    const messageInput = dialogBody.querySelector("#connect-message-input");
    const contactList = dialogBody.querySelector("#connect-contact-list");
    const contactCount = dialogBody.querySelector("#connect-contact-count");
    const searchInput = dialogBody.querySelector("#connect-search");
    const requestList = dialogBody.querySelector("#connect-requests");
    const directoryList = dialogBody.querySelector("#connect-directory-list");
    const emptyPanel = dialogBody.querySelector("#connect-empty");
    const chatPanel = dialogBody.querySelector("#connect-chat");
    const directoryPanel = dialogBody.querySelector("#connect-directory");
    const notifications = dialogBody.querySelector("#connect-notifications");

    function setStatus(message) {
      statusLabel.textContent = message;
    }

    function setFormStatus(element, message, isError = true) {
      element.textContent = message;
      element.dataset.error = String(isError);
    }

    async function api(path, options = {}) {
      const headers = new Headers(options.headers || {});
      if (options.body) headers.set("Content-Type", "application/json");
      const response = await fetch(path, {
        ...options,
        headers,
        credentials: "same-origin",
        cache: "no-store",
      });
      let payload = {};
      try {
        payload = await response.json();
      } catch {
        payload = {};
      }
      if (!response.ok) {
        const error = new Error(payload.error || `Request failed with status ${response.status}.`);
        error.status = response.status;
        throw error;
      }
      return payload;
    }

    function setAuthMode(mode) {
      authMode = mode;
      const registering = mode === "register";
      authTitle.textContent = registering ? "Create your account" : "Welcome back";
      authSubmit.textContent = registering ? "Create account" : "Sign in";
      authSwitch.textContent = registering ? "Already have an account? Sign in" : "New here? Create an account";
      passwordInput.autocomplete = registering ? "new-password" : "current-password";
      passwordInput.placeholder = registering ? "At least 12 characters" : "Your password";
      passwordInput.minLength = registering ? 12 : 1;
      setFormStatus(authError, "", false);
    }

    function setCurrentUser(newUser) {
      user = newUser;
      authPanel.hidden = true;
      workspace.hidden = false;
      dialogBody.querySelector("#connect-account-name").textContent = user.username;
      dialogBody.querySelector("#connect-account-name").hidden = false;
      dialogBody.querySelector("#connect-signout").hidden = false;
      dialogBody.querySelector("#connect-sidebar-username").textContent = user.username;
      dialogBody.querySelector("#connect-account-avatar").textContent = user.username[0].toUpperCase();
      connectSocket();
      loadContacts();
    }

    function setView(view) {
      currentView = view;
      dialogBody.querySelectorAll("[data-connect-view]").forEach((button) => {
        if (button.dataset.connectView === view) button.setAttribute("aria-current", "page");
        else button.removeAttribute("aria-current");
      });
      const isContacts = view === "contacts";
      dialogBody.querySelector("#connect-contact-heading").textContent = isContacts ? "Contacts" : "Private chats";
      dialogBody.querySelector("#connect-command-context").textContent = isContacts ? "People" : "Private chat";
      contactList.hidden = isContacts;
      directoryPanel.hidden = !isContacts;
      chatPanel.hidden = isContacts || !selectedContact;
      emptyPanel.hidden = isContacts || Boolean(selectedContact);
      const emptyHeading = emptyPanel.querySelector("h2");
      const emptyCopy = emptyPanel.querySelector("p");
      emptyHeading.textContent = "Choose someone to message";
      emptyCopy.textContent = "Add someone by username. Private messages are only available between accepted contacts.";
      filterConversations();
    }

    function makeContactButton(contact, directory = false) {
      const button = document.createElement("button");
      button.className = "connect-contact-button";
      button.type = "button";
      button.dataset.username = contact.username.toLowerCase();
      if (selectedContact?.username === contact.username && !directory) button.setAttribute("aria-current", "true");
      const avatar = document.createElement("span");
      avatar.className = "connect-avatar";
      avatar.setAttribute("aria-hidden", "true");
      avatar.textContent = contact.username[0].toUpperCase();
      const copy = document.createElement("span");
      copy.className = "connect-contact-copy";
      const name = document.createElement("strong");
      name.textContent = contact.username;
      const presence = document.createElement("span");
      presence.textContent = contact.online ? "Online" : "Offline";
      copy.append(name, presence);
      button.append(avatar, copy);
      const unread = unreadCounts.get(contact.username) || 0;
      if (!directory && unread) {
        const badge = document.createElement("span");
        badge.className = "connect-unread";
        badge.textContent = String(unread);
        button.append(badge);
      }
      button.addEventListener("click", () => openConversation(contact));
      return button;
    }

    function renderContacts() {
      contactList.replaceChildren();
      directoryList.replaceChildren();
      if (!contacts.length) {
        const empty = document.createElement("p");
        empty.className = "connect-add-status";
        empty.textContent = "No contacts yet. Add someone by username.";
        contactList.append(empty);
        directoryList.append(empty.cloneNode(true));
      } else {
        contacts.forEach((contact) => {
          contactList.append(makeContactButton(contact));
          directoryList.append(makeContactButton(contact, true));
        });
      }
      filterConversations();
      if (selectedContact) {
        selectedContact = contacts.find((contact) => contact.username === selectedContact.username) || selectedContact;
        updateSelectedContactHeader();
      }
    }

    function filterConversations() {
      const query = searchInput.value.trim().toLocaleLowerCase();
      const buttons = [...contactList.querySelectorAll(".connect-contact-button")];
      let visible = 0;
      buttons.forEach((button) => {
        button.hidden = query !== "" && !button.dataset.username.includes(query);
        if (!button.hidden) visible += 1;
      });
      contactCount.textContent = query
        ? `${visible} of ${contacts.length}`
        : String(contacts.length);
      let empty = contactList.querySelector(".connect-search-empty");
      if (query && contacts.length && visible === 0) {
        if (!empty) {
          empty = document.createElement("p");
          empty.className = "connect-add-status connect-search-empty";
          empty.textContent = "No chats match your search.";
          contactList.append(empty);
        }
      } else {
        empty?.remove();
      }
    }

    function renderRequests() {
      requestList.replaceChildren();
      if (!requests.length) {
        const empty = document.createElement("p");
        empty.className = "connect-add-status";
        empty.textContent = "No pending requests";
        requestList.append(empty);
        return;
      }
      requests.forEach((request) => {
        const card = document.createElement("div");
        card.className = "connect-request";
        const name = document.createElement("span");
        name.className = "connect-request-name";
        name.textContent = request.direction === "incoming"
          ? `${request.username} wants to connect`
          : `Request sent to ${request.username}`;
        card.append(name);
        if (request.direction === "incoming") {
          const actions = document.createElement("div");
          actions.className = "connect-request-actions";
          for (const [label, accepted] of [["Accept", true], ["Decline", false]]) {
            const button = document.createElement("button");
            button.type = "button";
            button.textContent = label;
            button.addEventListener("click", async () => {
              button.disabled = true;
              try {
                await api("/api/messaging/contacts/respond", {
                  method: "POST",
                  body: JSON.stringify({ username: request.username, accepted }),
                });
                await loadContacts();
                setFormStatus(dialogBody.querySelector("#connect-add-status"), accepted ? `${request.username} added to contacts.` : "Request declined.", false);
              } catch (error) {
                setFormStatus(dialogBody.querySelector("#connect-add-status"), error.message);
              } finally {
                button.disabled = false;
              }
            });
            actions.append(button);
          }
          card.append(actions);
        }
        requestList.append(card);
      });
    }

    async function loadContacts() {
      if (!user || !active) return;
      try {
        const result = await api("/api/messaging/contacts");
        contacts = result.contacts;
        requests = result.requests;
        renderContacts();
        renderRequests();
      } catch (error) {
        setStatus(`Contacts unavailable: ${error.message}`);
      }
    }

    function updateSelectedContactHeader() {
      if (!selectedContact) return;
      dialogBody.querySelector("#connect-chat-name").textContent = selectedContact.username;
      dialogBody.querySelector("#connect-chat-avatar").textContent = selectedContact.username[0].toUpperCase();
      dialogBody.querySelector("#connect-chat-presence").textContent = selectedContact.online ? "Online" : "Offline";
    }

    async function openConversation(contact) {
      selectedContact = contact;
      unreadCounts.delete(contact.username);
      setView("messages");
      renderContacts();
      messageList.replaceChildren();
      const loading = document.createElement("p");
      loading.className = "connect-add-status";
      loading.textContent = "Loading message history…";
      messageList.append(loading);
      try {
        const result = await api(`/api/messaging/messages?with=${encodeURIComponent(contact.username)}`);
        if (selectedContact?.username !== contact.username) return;
        messageList.replaceChildren();
        if (!result.messages.length) {
          const empty = document.createElement("p");
          empty.className = "connect-add-status";
          empty.textContent = "No messages yet. Start the conversation.";
          messageList.append(empty);
        } else {
          result.messages.forEach(appendMessage);
        }
        messageList.scrollTop = messageList.scrollHeight;
        messageInput.focus();
      } catch (error) {
        messageList.replaceChildren();
        const failure = document.createElement("p");
        failure.className = "connect-form-status";
        failure.textContent = `Message history unavailable: ${error.message}`;
        messageList.append(failure);
      }
    }

    function appendMessageToList(message, list) {
      if (list.querySelector(`[data-message-id="${message.id}"]`)) return;
      const placeholder = list.querySelector(".connect-add-status");
      if (placeholder) placeholder.remove();
      const item = document.createElement("article");
      item.className = `connect-message${message.sender === user.username ? " mine" : ""}`;
      item.dataset.messageId = String(message.id);
      const avatar = document.createElement("span");
      avatar.className = "connect-message-avatar";
      avatar.setAttribute("aria-hidden", "true");
      avatar.textContent = message.sender[0].toUpperCase();
      const content = document.createElement("div");
      content.className = "connect-message-content";
      const meta = document.createElement("div");
      meta.className = "connect-message-meta";
      const sender = document.createElement("strong");
      sender.textContent = message.sender === user.username ? "You" : message.sender;
      const time = document.createElement("time");
      time.dateTime = new Date(message.created_at * 1000).toISOString();
      time.textContent = new Date(message.created_at * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
      meta.append(sender, time);
      const body = document.createElement("div");
      body.className = "connect-message-bubble";
      body.textContent = message.body;
      content.append(meta, body);
      item.append(avatar, content);
      list.append(item);
      list.scrollTop = list.scrollHeight;
    }

    function appendMessage(message) {
      appendMessageToList(message, messageList);
    }

    function showMessageNotification(message) {
      const card = document.createElement("article");
      card.className = "connect-notification";
      const heading = document.createElement("strong");
      heading.textContent = `Message from ${message.sender}`;
      const preview = document.createElement("span");
      preview.className = "connect-notification-preview";
      preview.textContent = message.body;
      const actions = document.createElement("div");
      actions.className = "connect-notification-actions";
      const openButton = document.createElement("button");
      openButton.type = "button";
      openButton.textContent = "Open message";
      openButton.addEventListener("click", () => {
        dismissNotification(card);
        const contact = contacts.find((item) => item.username === message.sender);
        if (contact) void openConversation(contact);
      });
      const dismissButton = document.createElement("button");
      dismissButton.type = "button";
      dismissButton.className = "connect-notification-dismiss";
      dismissButton.setAttribute("aria-label", "Dismiss message notification");
      dismissButton.textContent = "×";
      dismissButton.addEventListener("click", () => dismissNotification(card));
      actions.append(openButton, dismissButton);
      card.append(heading, preview, actions);
      notifications.prepend(card);
      while (notifications.children.length > 3) {
        dismissNotification(notifications.lastElementChild);
      }
      const timer = window.setTimeout(() => dismissNotification(card), 8000);
      notificationTimers.set(card, timer);
    }

    function dismissNotification(card) {
      const timer = notificationTimers.get(card);
      if (timer !== undefined) {
        window.clearTimeout(timer);
        notificationTimers.delete(card);
      }
      card.remove();
    }

    function clearMessageNotifications() {
      notificationTimers.forEach((timer) => window.clearTimeout(timer));
      notificationTimers.clear();
      notifications.replaceChildren();
    }

    function connectSocket() {
      if (!active || !user || socket?.readyState === WebSocket.OPEN || socket?.readyState === WebSocket.CONNECTING) return;
      const protocol = location.protocol === "https:" ? "wss:" : "ws:";
      const connection = new WebSocket(`${protocol}//${location.host}/api/messaging/socket`);
      socket = connection;
      setStatus("Connecting…");
      connection.addEventListener("open", () => {
        if (socket !== connection) return;
        setStatus("Connected");
        loadContacts();
      });
      connection.addEventListener("message", (event) => {
        let payload;
        try {
          payload = JSON.parse(event.data);
        } catch {
          setStatus("Received an invalid live update.");
          return;
        }
        handleLiveEvent(payload).catch((error) => setStatus(`Live update failed: ${error.message}`));
      });
      connection.addEventListener("close", () => {
        if (socket !== connection) return;
        socket = null;
        if (!active || !user) return;
        setStatus("Connection lost. Reconnecting…");
        reconnectTimer = window.setTimeout(connectSocket, 2500);
      });
      connection.addEventListener("error", () => {
        if (socket === connection && active && user) setStatus("Live connection unavailable. Retrying…");
      });
    }

    async function handleLiveEvent(payload) {
      if (payload.type === "ready") {
        setStatus("Connected");
      } else if (payload.type === "message") {
        const message = payload.message;
        const other = message.sender === user.username ? message.recipient : message.sender;
        if (currentView === "messages" && selectedContact?.username === other) {
          appendMessage(message);
        } else if (message.sender !== user.username) {
          unreadCounts.set(other, (unreadCounts.get(other) || 0) + 1);
          renderContacts();
        }
        if (message.sender !== user.username) showMessageNotification(message);
      } else if (payload.type === "contact_request" || payload.type === "contact_status" || payload.type === "contacts_changed") {
        await loadContacts();
        if (payload.type === "contact_request") setStatus(`${payload.from.username} sent a contact request.`);
        if (payload.type === "contact_status") setStatus(`${payload.username} ${payload.status} your contact request.`);
      } else if (payload.type === "presence") {
        const contact = contacts.find((item) => item.username === payload.username);
        if (contact) {
          contact.online = payload.online;
          renderContacts();
        }
      }
    }

    function closeMessagingApp() {
      if (!active) return;
      active = false;
      window.clearTimeout(reconnectTimer);
      clearMessageNotifications();
      if (socket) {
        const connection = socket;
        socket = null;
        connection.close();
      }
      closeWorkspace();
    }

    async function signOut() {
      try {
        await api("/api/messaging/logout", { method: "POST", body: "{}" });
      } catch (error) {
        setStatus(`Sign out failed: ${error.message}`);
        return;
      }
      if (socket) {
        const connection = socket;
        socket = null;
        connection.close();
      }
      user = null;
      contacts = [];
      requests = [];
      selectedContact = null;
      unreadCounts.clear();
      searchInput.value = "";
      setView("messages");
      clearMessageNotifications();
      workspace.hidden = true;
      authPanel.hidden = false;
      dialogBody.querySelector("#connect-account-name").hidden = true;
      dialogBody.querySelector("#connect-signout").hidden = true;
      passwordInput.value = "";
      setAuthMode("login");
      setStatus("Signed out");
    }

    authSwitch.addEventListener("click", () => setAuthMode(authMode === "register" ? "login" : "register"));
    authForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      authSubmit.disabled = true;
      setFormStatus(authError, "", false);
      const username = dialogBody.querySelector("#connect-username").value.trim();
      const password = passwordInput.value;
      try {
        const path = authMode === "register" ? "/api/messaging/register" : "/api/messaging/login";
        const result = await api(path, { method: "POST", body: JSON.stringify({ username, password }) });
        passwordInput.value = "";
        setCurrentUser(result.user);
      } catch (error) {
        setFormStatus(authError, error.message);
      } finally {
        authSubmit.disabled = false;
      }
    });

    dialogBody.querySelector("#connect-add-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const input = dialogBody.querySelector("#connect-add-username");
      const button = event.currentTarget.querySelector("button");
      button.disabled = true;
      setFormStatus(dialogBody.querySelector("#connect-add-status"), "", false);
      try {
        const result = await api("/api/messaging/contacts/request", {
          method: "POST",
          body: JSON.stringify({ username: input.value.trim() }),
        });
        input.value = "";
        setFormStatus(dialogBody.querySelector("#connect-add-status"), `Request sent to ${result.username}.`, false);
        await loadContacts();
      } catch (error) {
        setFormStatus(dialogBody.querySelector("#connect-add-status"), error.message);
      } finally {
        button.disabled = false;
      }
    });

    dialogBody.querySelectorAll("[data-connect-view]").forEach((button) => {
      button.addEventListener("click", () => setView(button.dataset.connectView));
    });
    dialogBody.querySelector("#connect-new-chat").addEventListener("click", () => {
      setView("messages");
      dialogBody.querySelector("#connect-add-username").focus();
    });
    searchInput.addEventListener("input", filterConversations);
    dialogBody.querySelector("#connect-compose").addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!selectedContact) return;
      const body = messageInput.value.trim();
      if (!body) return;
      const sendButton = event.currentTarget.querySelector("button");
      sendButton.disabled = true;
      try {
        const result = await api("/api/messaging/messages", {
          method: "POST",
          body: JSON.stringify({ to: selectedContact.username, body }),
        });
        appendMessage(result.message);
        messageInput.value = "";
        setStatus("Message sent");
      } catch (error) {
        setStatus(`Message could not be sent: ${error.message}`);
      } finally {
        sendButton.disabled = false;
      }
    });
    messageInput.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        dialogBody.querySelector("#connect-compose").requestSubmit();
      }
    });
    dialogBody.querySelector("#connect-signout").addEventListener("click", signOut);
    dialogBody.querySelector("#connect-sidebar-signout").addEventListener("click", signOut);
    dialogBody.querySelector("#connect-close").addEventListener("click", closeMessagingApp);

    setAuthMode("register");
    api("/api/messaging/me")
      .then((result) => setCurrentUser(result.user))
      .catch((error) => {
        if (error.status === 401) {
          authPanel.hidden = false;
          workspace.hidden = true;
        } else {
          setFormStatus(authError, `Messaging service unavailable: ${error.message}`);
        }
      });
    return closeMessagingApp;
  };
})();
