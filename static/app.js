const state = { user: null, books: [], category: "", authMode: "login", pendingView: "", pendingDeleteBook: null, reader: null, readerPages: [], readerPage: -1, readerTurning: false, editorRange: null, customCoverData: "", toastTimer: null, notificationCount: 0 };
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

async function api(path, options = {}) {
  const response = await fetch(`/api${path}`, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || "The library could not complete that request.");
  return data;
}

function toast(message) {
  const element = $("#toast");
  element.textContent = message;
  element.classList.add("show");
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => element.classList.remove("show"), 2800);
}

function escapeHTML(value = "") {
  return String(value).replace(/[&<>"']/g, char => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));
}

function coverClass(book) {
  return ["lantern", "moon", "roses", "map"].includes(book.cover) ? `cover-${book.cover}` : "cover-custom";
}

function applyCoverImages(root = document) {
  const covers = root instanceof Element && root.matches(".cover-custom")
    ? [root, ...$$(".cover-custom", root)]
    : $$(".cover-custom", root);
  covers.forEach(element => {
    if (element.dataset.coverUrl) {
      element.style.backgroundImage = `linear-gradient(#130d0950,#130d0950), url("${element.dataset.coverUrl}")`;
    }
  });
}

function card(book, inCollection = false) {
  return `<article class="book-card">
    <div class="book-art ${coverClass(book)}" data-cover-url="${escapeHTML(book.cover)}" data-read="${book.id}" role="button" tabindex="0" aria-label="Read ${escapeHTML(book.title)}">
      <div class="book-art-title">${escapeHTML(book.title)}</div><div class="book-art-author">${escapeHTML(book.author)}</div>
    </div>
    <div class="book-meta"><div class="book-topline"><span class="book-category">${escapeHTML(book.category)}</span>
      ${inCollection ? "" : `<button class="favorite-button ${book.is_favorite ? "saved" : ""}" data-favorite="${book.id}" aria-label="${book.is_favorite ? "Remove from" : "Add to"} My Collection" title="${book.is_favorite ? "Remove from" : "Add to"} My Collection">${book.is_favorite ? "♥" : "♡"}</button>`}</div>
      <h3 class="book-title" data-read="${book.id}">${escapeHTML(book.title)}</h3><div class="book-author">by ${escapeHTML(book.author)}</div>
      <p class="book-description">${escapeHTML(book.description)}</p><div class="book-stats"><span>♡ ${book.likes} saved</span><span>◉ ${book.reads} reads</span></div>
      ${inCollection ? `<button class="remove-collection-button" data-favorite="${book.id}">− Remove from My Collection</button>` : ""}
    </div></article>`;
}

async function loadBooks() {
  const query = encodeURIComponent($("#search").value.trim());
  const category = encodeURIComponent(state.category);
  const sort = $("#sort-select").value;
  const { books } = await api(`/books?q=${query}&sort=${sort}&category=${category}`);
  state.books = books;
  $("#book-grid").innerHTML = books.map(book => card(book)).join("");
  applyCoverImages($("#book-grid"));
  $("#empty-books").hidden = books.length > 0;
  updateCount();
}

function updateCount() {
  if (!state.user) { $("#collection-count").textContent = "0"; return; }
  api("/collection").then(({ books }) => { $("#collection-count").textContent = books.length; }).catch(error => toast(error.message));
}

function showView(name) {
  if ((name === "collection" || name === "collections" || name === "notifications" || name === "scroll") && !state.user) {
    state.pendingView = name;
    openAuth("login");
    toast(name === "scroll" ? "Sign in to send the keeper a scroll." : name === "notifications" ? "Sign in to see new-volume notices." : "Sign in to enter your collection.");
    return;
  }
  if (name === "studio" && !state.user?.is_admin) return;
  $$(".view").forEach(view => view.classList.toggle("active", view.id === `view-${name}`));
  $$(".nav-link").forEach(link => link.classList.toggle("active", link.dataset.nav === name));
  if (name === "collection") loadCollection();
  if (name === "notifications") loadNotifications();
  if (name === "collections") loadFellowship();
  if (name === "scroll") {
    $("#scroll-form").reset();
    $("#scroll-error").textContent = "";
  }
  if (name === "studio") loadStudio();
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function updateNotificationCount(count) {
  state.notificationCount = count;
  const badge = $("#notification-count");
  badge.textContent = count > 99 ? "99+" : String(count);
  badge.hidden = count === 0;
}

function renderNotifications(notifications) {
  const list = $("#notification-list");
  list.innerHTML = notifications.map(notification => `
    <button class="notification-row ${notification.read_at ? "" : "unread"}" data-notification="${notification.id}" data-book="${notification.book_id}">
      <span class="notification-mark" aria-hidden="true">${notification.read_at ? "✧" : "✦"}</span>
      <span class="notification-copy"><strong>A new volume has arrived</strong><span>${escapeHTML(notification.title)} · by ${escapeHTML(notification.author)}</span><small>${escapeHTML(notification.created_at)}</small></span>
      <span class="notification-open">Read volume ↗</span>
    </button>`).join("");
  $("#empty-notifications").hidden = notifications.length > 0;
  list.hidden = notifications.length === 0;
}

async function refreshNotifications(alertOnNew = false) {
  if (!state.user) {
    updateNotificationCount(0);
    renderNotifications([]);
    return;
  }
  const { notifications, unread_count: unreadCount } = await api("/notifications");
  const hadNewNotice = unreadCount > state.notificationCount;
  updateNotificationCount(unreadCount);
  if ($("#view-notifications").classList.contains("active")) renderNotifications(notifications);
  if (alertOnNew && hadNewNotice) {
    toast(unreadCount === 1 ? "A new volume has arrived in your notices." : "New volumes have arrived in your notices.");
  }
}

async function loadNotifications() {
  try {
    await refreshNotifications();
  } catch (error) { toast(error.message); }
}

async function openNotification(notificationId, bookId) {
  try {
    await api(`/notifications/${notificationId}/read`, { method: "POST" });
    await refreshNotifications();
    showView("home");
    await openReader(bookId);
  } catch (error) { toast(error.message); }
}

async function loadCollection() {
  try {
    const data = await api("/collection");
    $("#collection-grid").innerHTML = data.books.map(book => card(book, true)).join("");
    applyCoverImages($("#collection-grid"));
    $("#empty-collection").hidden = data.books.length > 0;
    $("#collection-grid").hidden = data.books.length === 0;
  } catch (error) { toast(error.message); }
}

async function loadFellowship() {
  try {
    const { collections } = await api("/collections");
    const container = $("#fellowship-grid");
    container.innerHTML = collections.map(({ owner, books }) => `
    <article class="fellowship-card">
      <div class="fellowship-head">${owner.avatar ? `<img class="avatar" src="${escapeHTML(owner.avatar)}" alt="">` : `<span class="avatar">✧</span>`}
        <div><strong>${escapeHTML(owner.collection_name || "My Collection")}</strong><small>kept by ${escapeHTML(owner.username)} · ${books.length} treasured volume${books.length === 1 ? "" : "s"}${owner.bio ? ` · ${escapeHTML(owner.bio)}` : ""}</small></div>
      </div><div class="fellowship-books">${books.map(book => `<div class="mini-book" data-read="${book.id}"><div class="mini-book-art ${coverClass(book)}" data-cover-url="${escapeHTML(book.cover)}">${escapeHTML(book.title)}</div><div class="mini-book-title">${escapeHTML(book.title)}</div></div>`).join("") || `<span class="admin-empty">A collection in the making.</span>`}
      </div>
    </article>`).join("");
    applyCoverImages(container);
    $("#empty-fellowship").hidden = collections.length > 0;
    container.hidden = collections.length === 0;
  } catch (error) { toast(error.message); }
}

async function toggleFavorite(id) {
  if (!state.user) { openAuth("login"); toast("Sign in to save a book to your collection."); return; }
  try {
    const { favorited } = await api(`/books/${id}/favorite`, { method: "POST" });
    toast(favorited ? "Tucked safely into My Collection." : "Removed from My Collection.");
    await loadBooks();
    if ($("#view-collection").classList.contains("active")) await loadCollection();
    updateCount();
  } catch (error) { toast(error.message); }
}

async function openReader(id) {
  try {
    const { book } = await api(`/books/${id}`);
    state.reader = book;
    state.readerPages = [];
    state.readerPage = -1;
    renderReader();
    $("#reader-dialog").showModal();
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    await document.fonts.ready;
    if (state.reader === book) state.readerPages = paginateReaderPages(book.pages);
  } catch (error) { toast(error.message); }
}

function fitReaderCoverTitle(cover) {
  const title = $("h2", cover);
  if (!title) return;
  title.style.fontSize = "58px";
  while (
    Number.parseFloat(title.style.fontSize) > 12
    && (title.scrollWidth > title.clientWidth || title.scrollHeight > title.clientHeight)
  ) {
    title.style.fontSize = `${Number.parseFloat(title.style.fontSize) - 1}px`;
  }
}

function fitReaderPageContent(pageElement) {
  const content = $(".reader-page-content", pageElement);
  if (!content) return;
  content.style.fontSize = "";
  let fontSize = Number.parseFloat(getComputedStyle(content).fontSize);
  while (content.scrollHeight > content.clientHeight && fontSize > 12) {
    fontSize = Math.max(12, fontSize - 0.5);
    content.style.fontSize = `${fontSize}px`;
  }
}

function readerContentFits(measureContent, html) {
  measureContent.innerHTML = html;
  return measureContent.scrollHeight <= measureContent.clientHeight + 1;
}

function splitReaderBlock(block, measureContent) {
  const words = block.textContent.match(/\S+\s*/g) || [];
  const chunks = [];
  let chunk = "";
  const wrapText = text => {
    const wrapper = block.cloneNode(false);
    wrapper.textContent = text;
    return wrapper.outerHTML;
  };

  for (const word of words) {
    if (readerContentFits(measureContent, wrapText(chunk + word))) {
      chunk += word;
      continue;
    }
    if (chunk.trim()) chunks.push(wrapText(chunk.trim()));
    chunk = word.trimStart();
  }
  if (chunk.trim()) chunks.push(wrapText(chunk.trim()));
  return chunks.length ? chunks : [block.outerHTML];
}

function paginateReaderPages(pages) {
  const measurePage = document.createElement("article");
  measurePage.className = "reader-page reader-page-measure";
  measurePage.innerHTML = `<div class="reader-page-content"></div>`;
  $("#reader-content").append(measurePage);
  const measureContent = $(".reader-page-content", measurePage);
  const output = [];

  for (const [sourcePage, page] of pages.entries()) {
    const template = document.createElement("template");
    template.innerHTML = page.content || "";
    let fragment = [];
    const pushFragment = () => {
      output.push({ content: fragment.join(""), sourcePage });
      fragment = [];
    };

    for (const node of template.content.childNodes) {
      const html = node.nodeType === Node.TEXT_NODE
        ? escapeHTML(node.textContent)
        : node.outerHTML;
      if (readerContentFits(measureContent, fragment.join("") + html)) {
        fragment.push(html);
        continue;
      }

      if (fragment.length) pushFragment();
      if (readerContentFits(measureContent, html)) {
        fragment.push(html);
        continue;
      }

      if (node.nodeType === Node.ELEMENT_NODE || node.nodeType === Node.TEXT_NODE) {
        const block = node.nodeType === Node.TEXT_NODE
          ? Object.assign(document.createElement("p"), { textContent: node.textContent })
          : node;
        fragment.push(...splitReaderBlock(block, measureContent));
        while (fragment.length) {
          output.push({ content: fragment.shift(), sourcePage });
        }
      } else {
        fragment.push(html);
      }
    }

    if (fragment.length || !template.content.childNodes.length) pushFragment();
  }

  measurePage.remove();
  return output;
}

function renderReader(direction = 0) {
  const book = state.reader;
  const cover = state.readerPage === -1;
  const pages = state.readerPages.length ? state.readerPages : book.pages;
  const page = pages[state.readerPage] || { content: "" };
  const transitionClass = direction > 0 ? " reader-swipe-in-forward" : direction < 0 ? " reader-swipe-in-back" : "";
  const stars = Array.from({ length: 24 }, (_, index) =>
    `<i class="reader-star" style="--star-x:${(index * 47 + 11) % 100}%;--star-y:${(index * 31 + 7) % 100}%;--star-delay:${(index % 9) * -0.37}s"></i>`
  ).join("");
  const comets = Array.from({ length: 12 }, (_, index) =>
    `<i class="reader-comet${index % 3 === 0 ? " bright" : ""}" style="--comet-y:${(index * 37 + 9) % 88 + 6}%;--comet-delay:${index * -0.5}s"></i>`
  ).join("");
  const planets = Array.from({ length: 5 }, (_, index) =>
    `<i class="reader-planet planet-${index + 1}"></i>`
  ).join("");
  $("#reader-content").innerHTML = `<div class="reader-table"><div class="reader-cosmos" aria-hidden="true">${stars}${planets}${comets}</div><div class="reader-volume${cover ? " is-closed" : " is-open"}${transitionClass}">
    ${cover
      ? `<div class="reader-cover ${coverClass(book)}" data-cover-url="${escapeHTML(book.cover)}"><div><div class="eyebrow" style="justify-content:center">A COSMIC INK VOLUME</div><h2>${escapeHTML(book.title)}</h2><p>by ${escapeHTML(book.author)}</p></div></div>`
      : `<div class="reader-book-title">${escapeHTML(book.title)} · ${escapeHTML(book.author)}</div><div class="reader-sheet"><article class="reader-page"><div class="reader-page-content">${page.content}</div></article></div>`}
    <div class="reader-footer">
      <button data-reader-prev ${state.readerPage < 0 ? "disabled" : ""}>← Previous</button>
      <span class="reader-counter">${cover ? "The cover" : `Page ${state.readerPage + 1} of ${pages.length}`}</span>
      <button data-reader-next>${cover ? "Open the book →" : state.readerPage + 1 < pages.length ? "Turn the page →" : "Close the book ×"}</button>
    </div>
  </div></div>`;
  const readerCover = $(".reader-cover", $("#reader-content"));
  if (readerCover) {
    applyCoverImages(readerCover);
    fitReaderCoverTitle(readerCover);
    document.fonts.ready.then(() => {
      if (readerCover.isConnected) fitReaderCoverTitle(readerCover);
    });
  } else {
    const readerPage = $(".reader-page", $("#reader-content"));
    fitReaderPageContent(readerPage);
    document.fonts.ready.then(() => {
      if (readerPage.isConnected) fitReaderPageContent(readerPage);
    });
  }
}

window.addEventListener("resize", () => {
  const readerCover = $(".reader-cover", $("#reader-content"));
  if (readerCover) fitReaderCoverTitle(readerCover);
  if (!$("#reader-dialog").open || !state.reader) return;
  const sourcePage = state.readerPages[state.readerPage]?.sourcePage ?? 0;
  state.readerPages = paginateReaderPages(state.reader.pages);
  if (state.readerPage >= 0) {
    state.readerPage = Math.max(0, state.readerPages.findIndex(page => page.sourcePage === sourcePage));
    renderReader();
  }
});

function turnReader(direction) {
  if (!state.reader || state.readerTurning) return;
  if (direction < 0 && state.readerPage < 0) return;
  state.readerTurning = true;
  const volume = $(".reader-volume", $("#reader-content"));
  const pages = state.readerPages.length ? state.readerPages : state.reader.pages;
  volume.classList.add(direction > 0 ? "reader-swipe-out-forward" : "reader-swipe-out-back");
  window.setTimeout(() => {
    if (direction > 0 && state.readerPage + 1 >= pages.length) {
      state.readerTurning = false;
      $("#reader-dialog").close();
      return;
    }
    state.readerPage += direction;
    renderReader(direction);
    window.setTimeout(() => { state.readerTurning = false; }, 220);
  }, 180);
}

function openAuth(mode = "login") {
  state.authMode = mode;
  $("#auth-error").textContent = "";
  $("#auth-title").innerHTML = mode === "signup" ? "Join the <em>fellowship.</em>" : "Come on <em>in.</em>";
  $("#auth-subtitle").textContent = mode === "signup" ? "Choose your name in the fellowship; we will add @cosmicink." : "Your quiet corner of the library is waiting.";
  $("#signup-fields").hidden = mode !== "signup";
  $$("input", $("#signup-fields")).forEach(input => { input.required = mode === "signup"; });
  $("#auth-form").elements.username.required = true;
  updateIdentityPreview();
  $("#auth-submit").innerHTML = mode === "signup" ? "Create your account <span>↗</span>" : "Sign in to Cosmic Ink <span>↗</span>";
  $("#auth-swap").innerHTML = mode === "signup" ? "Already know your way? <u>Sign in</u>" : "New here? <u>Join the library</u>";
  $("#auth-dialog").showModal();
}

function renderAccount() {
  const collectionName = state.user?.collection_name || "My Collection";
  $("#collection-nav-label").textContent = collectionName;
  $("#collection-heading").textContent = collectionName;
  const area = $("#account-area");
  if (!state.user) {
    area.innerHTML = `<button class="quiet-button" data-action="login">Sign in</button><button class="button button-small" data-action="signup">Join the library <span>↗</span></button>`;
    return;
  }
  area.innerHTML = `${state.user.is_admin ? `<button class="button button-small" data-nav="studio">The Scriptorium</button>` : ""}
    <button class="quiet-button settings-trigger" data-action="settings" aria-label="Account settings" title="Account settings">${state.user.avatar ? `<img src="${escapeHTML(state.user.avatar)}" alt="">` : `<span class="profile-fallback" aria-hidden="true">${escapeHTML(state.user.username.slice(0, 1).toUpperCase())}</span>`}</button>`;
}

async function signOut() {
  try {
    await api("/auth/logout", { method: "POST" });
    state.user = null;
    renderAccount();
    updateNotificationCount(0);
    $("#settings-dialog").close();
    showView("home");
    updateCount();
    toast("Until the next chapter.");
  } catch (error) { toast(error.message); }
}

function openDeleteAccount() {
  $("#settings-dialog").close();
  $("#delete-password").value = "";
  $("#delete-confirmation").value = "";
  $("#delete-error").textContent = "";
  $("#delete-account-dialog").showModal();
}

async function refreshUser() {
  const { user } = await api("/me");
  state.user = user;
  renderAccount();
  updateCount();
  await refreshNotifications();
}

async function loadStudio() {
  if (!state.user?.is_admin) return;
  try {
    const [analytics, { books }, inbox] = await Promise.all([
      api("/admin/analytics"),
      api("/admin/books"),
      api("/admin/scrolls"),
    ]);
    const metrics = [
      ["Souls in the library", analytics.counts.users, `${analytics.counts.new_users} joined this week`],
      ["New readers", analytics.counts.new_users, "accounts created in 7 days"],
      ["Daily readers", analytics.counts.active_users, "read in the past day"],
      ["Weekly readers", analytics.counts.weekly_active_users, "read in the past 7 days"],
      ["Monthly readers", analytics.counts.monthly_active_users, "read in the past 30 days"],
      ["Published volumes", analytics.counts.books, `${analytics.counts.drafts} works in progress`],
      ["Books saved", analytics.counts.saved, `${analytics.counts.avg_saved_per_user ?? 0} average per reader`],
      ["Pages turned", analytics.counts.reads, `${analytics.counts.avg_reads_per_book ?? 0} average per volume`],
      ["Public shelves", analytics.counts.public_collections, "open to the Fellowship"],
      ["Scrolls received", analytics.counts.received_scrolls, `${analytics.counts.unread_scrolls} unread`],
    ];
    $("#reset-analytics").textContent = "Reset statistics";
    $("#analytics").innerHTML = metrics.map(([label, value, note]) => `<article class="metric-card"><div class="metric-label">${label}</div><div class="metric-value">${value}</div><div class="metric-note">${note}</div></article>`).join("");
    const maxDaily = Math.max(1, ...analytics.activity.map(day => day.reads + day.saves + day.signups));
    $("#activity-chart").innerHTML = analytics.activity.map(day => {
      const total = day.reads + day.saves + day.signups;
      const height = Math.max(6, Math.round(total / maxDaily * 100));
      return `<div class="activity-day" title="${day.day}: ${day.reads} reads, ${day.saves} saves, ${day.signups} signups"><div class="activity-bar"><span style="height:${height}%"></span></div><b>${escapeHTML(day.day.slice(5))}</b><small>${total}</small></div>`;
    }).join("");
    const maxCategory = Math.max(1, ...analytics.categories.map(item => item.books));
    $("#category-chart").innerHTML = analytics.categories.map(item => `<div class="category-stat"><div><span>${escapeHTML(item.category)}</span><b>${item.books} volumes · ${item.saves} saves</b></div><div class="category-track"><i style="width:${Math.round(item.books / maxCategory * 100)}%"></i></div></div>`).join("") || `<p class="admin-empty">No published categories yet.</p>`;
    const renderRanked = (books, metric) => books.map((book, index) => `<div class="insight-row"><span class="insight-rank">${String(index + 1).padStart(2, "0")}</span><div><strong>${escapeHTML(book.title)}</strong><small>${escapeHTML(book.author)}</small></div><span class="insight-count">${book[metric]} ${metric === "likes" ? "♡" : "reads"}</span></div>`).join("") || `<p class="admin-empty">The first pages are still being turned.</p>`;
    $("#most-liked-books").innerHTML = renderRanked(analytics.most_liked, "likes");
    $("#most-read-books").innerHTML = renderRanked(analytics.most_read, "reads");
    $("#recent-readers").innerHTML = analytics.recent_users.map(reader => `<div class="insight-row"><span class="insight-rank">✧</span><div><strong>${escapeHTML(reader.username)}</strong><small>${escapeHTML(reader.email)}</small></div><span class="insight-date">${escapeHTML(reader.created_at.slice(0, 10))}</span></div>`).join("") || `<p class="admin-empty">The fellowship is waiting to welcome its first reader.</p>`;
    $("#scroll-total").textContent = `(${inbox.total})`;
    $("#admin-scrolls").innerHTML = inbox.scrolls.map(scroll => `<button class="insight-row scroll-inbox-row ${scroll.read_at ? "" : "unread"}" data-scroll-message="${scroll.id}"><span class="insight-rank">${scroll.read_at ? "↗" : "✉"}</span><span class="scroll-row-content"><strong>${escapeHTML(scroll.sender_username)}</strong><small>${escapeHTML(scroll.subject || scroll.body.slice(0, 65))}</small></span><span class="insight-date">${escapeHTML(scroll.created_at.slice(0, 10))}</span></button>`).join("") || `<p class="admin-empty">No scrolls have arrived yet.</p>`;
    $("#admin-book-list").innerHTML = books.map(book => `<div class="admin-book-item"><div class="admin-book-thumb mini-book-art ${coverClass(book)}" data-cover-url="${escapeHTML(book.cover)}"></div><div><strong>${escapeHTML(book.title)}</strong><small>${book.is_published ? "Published" : "Draft"} · ${book.likes} saved · ${book.reads} reads</small></div><button data-edit-book="${book.id}">Edit</button><button class="admin-delete-book" data-delete-book="${book.id}" data-book-title="${escapeHTML(book.title)}" aria-label="Delete ${escapeHTML(book.title)}">Delete</button></div>`).join("") || `<p class="admin-empty">Your writing desk awaits its first volume.</p>`;
    applyCoverImages($("#admin-book-list"));
  } catch (error) { toast(error.message); }
}

function addEditor(content = "") {
  const editor = document.createElement("div");
  editor.className = "page-editor";
  editor.contentEditable = "true";
  editor.dataset.placeholder = `A blank page awaits…`;
  editor.setAttribute("role", "textbox");
  editor.setAttribute("aria-multiline", "true");
  editor.innerHTML = content;
  $("#page-editors").append(editor);
}

function resetEditor() {
  $("#book-form").reset();
  $("#book-id").value = "";
  $("#book-cover").value = "lantern";
  $("#book-category").value = "Poetry";
  $("#book-published").checked = true;
  state.customCoverData = "";
  $("#custom-cover-file").value = "";
  $("#custom-cover").value = "";
  $("#page-editors").innerHTML = "";
  addEditor();
  $("#editor-heading").textContent = "New volume";
  $("#editor-kicker").textContent = "A FRESH PAGE";
  $("#custom-cover-wrap").hidden = true;
  updateCoverPreview();
}

async function editBook(id) {
  try {
    const { books } = await api("/admin/books");
    const book = books.find(item => item.id === Number(id));
    if (!book) return;
    $("#book-id").value = book.id;
    $("#book-title").value = book.title;
    $("#book-description").value = book.description;
    $("#book-category").value = ["Poetry", "Love", "Longing", "Reflection", "Gothic"].includes(book.category) ? book.category : "Poetry";
    const themed = ["lantern", "moon", "roses", "map"].includes(book.cover);
    $("#book-cover").value = themed ? book.cover : "custom";
    $("#custom-cover-wrap").hidden = themed;
    state.customCoverData = book.cover.startsWith("data:image/") ? book.cover : "";
    $("#custom-cover").value = themed || state.customCoverData ? "" : book.cover;
    $("#custom-cover-file").value = "";
    $("#book-published").checked = book.is_published;
    $("#page-editors").innerHTML = "";
    book.pages.forEach(addEditor);
    $("#editor-heading").textContent = "Return to this volume";
    $("#editor-kicker").textContent = "REVISE YOUR WORDS";
    updateCoverPreview();
    $("#book-form").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) { toast(error.message); }
}

async function submitBook(event) {
  event.preventDefault();
  const payload = {
    title: $("#book-title").value.trim(),
    description: $("#book-description").value.trim(),
    cover: $("#book-cover").value === "custom" ? state.customCoverData || $("#custom-cover").value.trim() : $("#book-cover").value,
    category: $("#book-category").value,
    is_published: $("#book-published").checked,
    pages: $$(".page-editor", $("#page-editors")).map(page => page.innerHTML || ""),
  };
  try {
    const id = $("#book-id").value;
    const saveButton = $("#save-book");
    saveButton.disabled = true;
    saveButton.textContent = "Saving…";
    await api(id ? `/admin/books/${id}` : "/admin/books", { method: id ? "PUT" : "POST", body: JSON.stringify(payload) });
    await refreshNotifications();
    toast(payload.is_published ? "Your volume is saved and published to the library." : "Your draft is safely saved.");
    resetEditor();
    await Promise.all([loadStudio(), loadBooks()]);
  } catch (error) { toast(error.message); }
  finally {
    $("#save-book").disabled = false;
    $("#save-book").innerHTML = 'Save volume <span>↗</span>';
  }
}

function updateCoverPreview() {
  const preview = $("#cover-preview");
  const title = $("#book-title").value.trim() || "Untitled volume";
  const selectedStyle = $("#book-cover").value;
  preview.className = `cover-preview ${selectedStyle === "custom" ? "cover-custom" : `cover-${selectedStyle}`}`;
  const image = state.customCoverData || $("#custom-cover").value.trim();
  preview.style.backgroundImage = selectedStyle === "custom" && image
    ? `linear-gradient(#130d0950,#130d0950), url("${image}")`
    : "";
  $("#cover-preview-title").textContent = title;
}

document.addEventListener("click", async event => {
  const nav = event.target.closest("[data-nav]");
  if (nav) { showView(nav.dataset.nav); return; }
  const notification = event.target.closest("[data-notification]");
  if (notification) {
    await openNotification(notification.dataset.notification, notification.dataset.book);
    return;
  }
  const action = event.target.closest("[data-action]")?.dataset.action;
  if (action === "login" || action === "signup") openAuth(action);
  if (action === "settings") {
    $("#settings-username").textContent = state.user.username;
    $("#settings-email").textContent = state.user.email || "";
    $("#settings-privacy").checked = state.user.is_public;
    $("#collection-name").value = state.user.collection_name || "My Collection";
    $("#profile-bio").value = state.user.bio || "";
    $("#avatar-file").value = "";
    $("#avatar-url").value = (state.user.avatar || "").startsWith("data:") ? "" : state.user.avatar || "";
    $("#settings-avatar").innerHTML = state.user.avatar ? `<img src="${escapeHTML(state.user.avatar)}" alt="">` : "✧";
    $("#profile-error").textContent = "";
    $("#open-delete-account").hidden = state.user.is_admin;
    $("#settings-dialog").showModal();
  }
  if (action === "logout") await signOut();
  if (action === "delete-account") openDeleteAccount();
  const favorite = event.target.closest("[data-favorite]");
  if (favorite) { toggleFavorite(favorite.dataset.favorite); return; }
  const read = event.target.closest("[data-read]");
  if (read) { openReader(read.dataset.read); return; }
  const close = event.target.closest("[data-close]");
  if (close) { $(`#${close.dataset.close}`).close(); return; }
  const edit = event.target.closest("[data-edit-book]");
  if (edit) { editBook(edit.dataset.editBook); return; }
  const deleteBook = event.target.closest("[data-delete-book]");
  if (deleteBook) {
    state.pendingDeleteBook = Number(deleteBook.dataset.deleteBook);
    $("#delete-book-title").textContent = `“${deleteBook.dataset.bookTitle}”?`;
    $("#delete-book-dialog").showModal();
    return;
  }
  const scroll = event.target.closest("[data-scroll-message]");
  if (scroll) { openScroll(scroll.dataset.scrollMessage); return; }
  if (event.target.closest("[data-reader-next]")) turnReader(1);
  if (event.target.closest("[data-reader-prev]")) turnReader(-1);
  if (event.target.closest("[data-scroll]")) $("#shelves").scrollIntoView({ behavior: "smooth" });
});

document.addEventListener("keydown", event => {
  const read = event.target.closest("[data-read]");
  if (read && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); openReader(read.dataset.read); }
  if ($("#reader-dialog").open && event.key === "ArrowRight") turnReader(1);
  if ($("#reader-dialog").open && event.key === "ArrowLeft") turnReader(-1);
});

let readerTouchStart = null;
$("#reader-content").addEventListener("touchstart", event => {
  if (event.touches.length === 1) {
    readerTouchStart = { x: event.touches[0].clientX, y: event.touches[0].clientY };
  }
}, { passive: true });

$("#reader-content").addEventListener("touchend", event => {
  if (!readerTouchStart || event.changedTouches.length !== 1) return;
  const dx = event.changedTouches[0].clientX - readerTouchStart.x;
  const dy = event.changedTouches[0].clientY - readerTouchStart.y;
  readerTouchStart = null;
  if (Math.abs(dx) < 48 || Math.abs(dx) < Math.abs(dy) * 1.25) return;
  event.preventDefault();
  turnReader(dx < 0 ? 1 : -1);
}, { passive: false });

$("#reset-analytics").addEventListener("click", () => $("#reset-analytics-dialog").showModal());
$("#confirm-reset-analytics").addEventListener("click", async () => {
  const button = $("#confirm-reset-analytics");
  button.disabled = true;
  try {
    await api("/admin/analytics/reset", { method: "POST" });
    $("#reset-analytics-dialog").close();
    await loadStudio();
    toast("Statistics reset. New activity will be counted from now on.");
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
  }
});

$("#confirm-delete-book").addEventListener("click", async () => {
  const id = state.pendingDeleteBook;
  if (!id) return;
  const button = $("#confirm-delete-book");
  button.disabled = true;
  try {
    await api(`/admin/books/${id}`, { method: "DELETE" });
    if ($("#book-id").value === String(id)) resetEditor();
    state.pendingDeleteBook = null;
    $("#delete-book-dialog").close();
    await Promise.all([loadStudio(), loadBooks()]);
    toast("The volume and its saved copies have been removed.");
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
  }
});

$("#auth-swap").addEventListener("click", () => openAuth(state.authMode === "login" ? "signup" : "login"));
$("#auth-form").addEventListener("submit", async event => {
  event.preventDefault();
  const fields = new FormData(event.currentTarget);
  const endpoint = state.authMode === "signup" ? "/auth/signup" : "/auth/login";
  const payload = state.authMode === "signup"
    ? { username: fields.get("username"), password: fields.get("password") }
    : { username: fields.get("username"), password: fields.get("password") };
  try {
    const result = await api(endpoint, { method: "POST", body: JSON.stringify(payload) });
    const current = await api("/me");
    state.user = current.user || result.user;
    $("#auth-dialog").close();
    renderAccount();
    updateCount();
    await refreshNotifications();
    toast(`Welcome${state.user.is_admin ? " back, Keeper" : `, ${state.user.username}`} ✦`);
    const pendingView = state.pendingView;
    state.pendingView = "";
    if (pendingView) showView(pendingView);
    else if (state.user.is_admin) showView("studio");
    else if ($("#view-collection").classList.contains("active")) loadCollection();
  } catch (error) { $("#auth-error").textContent = error.message; }
});

function updateIdentityPreview() {
  const username = $("#auth-form").elements.username.value.trim();
  $("#identity-value").textContent = `${username || "name"}@cosmicink`;
}

$("#auth-form").elements.username.addEventListener("input", updateIdentityPreview);

$("#scroll-form").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const submit = $("#send-scroll");
  submit.disabled = true;
  $("#scroll-error").textContent = "";
  try {
    await api("/scrolls", {
      method: "POST",
      body: JSON.stringify({
        subject: $("#scroll-subject").value,
        body: $("#scroll-body").value,
      }),
    });
    form.reset();
    toast("Your scroll has been delivered to the keeper.");
  } catch (error) {
    $("#scroll-error").textContent = error.message;
  } finally {
    submit.disabled = false;
  }
});

async function openScroll(id) {
  try {
    const { scroll } = await api(`/admin/scrolls/${id}`);
    $("#scroll-dialog-subject").textContent = scroll.subject || "A message from the Fellowship";
    $("#scroll-dialog-sender").textContent = `${scroll.sender_username} · ${scroll.sender_email} · ${scroll.created_at}`;
    $("#scroll-dialog-body").textContent = scroll.body;
    $("#scroll-dialog").showModal();
    await loadStudio();
  } catch (error) {
    toast(error.message);
  }
}

$("#settings-privacy").addEventListener("change", async event => {
  try {
    await api("/collection/privacy", { method: "PUT", body: JSON.stringify({ is_public: event.target.checked }) });
    toast(event.target.checked ? "Your shelves are open to the Fellowship." : "Your collection is now private.");
    state.user.is_public = event.target.checked;
  } catch (error) { event.target.checked = !event.target.checked; toast(error.message); }
});
$("#search").addEventListener("input", () => { clearTimeout(state.searchTimer); state.searchTimer = setTimeout(loadBooks, 180); });
$("#sort-select").addEventListener("change", loadBooks);
$("#category-row").addEventListener("click", event => {
  const button = event.target.closest("[data-category]");
  if (!button) return;
  state.category = button.dataset.category;
  $$(".category").forEach(item => item.classList.toggle("active", item === button));
  loadBooks();
});
$("#book-form").addEventListener("submit", submitBook);
$("#book-title").addEventListener("input", updateCoverPreview);
$("#custom-cover").addEventListener("input", event => {
  if (event.target.value) {
    state.customCoverData = "";
    $("#custom-cover-file").value = "";
  }
  updateCoverPreview();
});
$("#book-cover").addEventListener("change", event => { $("#custom-cover-wrap").hidden = event.target.value !== "custom"; updateCoverPreview(); });
$("#custom-cover-file").addEventListener("change", event => {
  const file = event.target.files[0];
  if (!file) return;
  if (!["image/png", "image/jpeg", "image/webp"].includes(file.type) || file.size > 1_000_000) {
    toast("Choose a PNG, JPEG, or WebP cover smaller than 1 MB.");
    event.target.value = "";
    state.customCoverData = "";
    updateCoverPreview();
    return;
  }
  const reader = new FileReader();
  reader.onload = () => { state.customCoverData = String(reader.result); $("#custom-cover").value = ""; updateCoverPreview(); };
  reader.onerror = () => toast("The cover image could not be read.");
  reader.readAsDataURL(file);
});
$("#new-book").addEventListener("click", resetEditor);
$("#add-page").addEventListener("click", () => addEditor());
$(".format-toolbar").addEventListener("click", event => {
  const format = event.target.closest("[data-format]")?.dataset.format;
  const block = event.target.closest("[data-block]")?.dataset.block;
  const selection = window.getSelection();
  const range = state.editorRange || (selection?.rangeCount ? selection.getRangeAt(0).cloneRange() : null);
  const editor = range?.startContainer.parentElement?.closest(".page-editor");
  if (!editor) return;
  editor.focus();
  selection.removeAllRanges();
  selection.addRange(range);
  if (format) document.execCommand(format, false);
  if (block === "h2") document.execCommand("formatBlock", false, "h2");
  if (block === "blockquote") document.execCommand("formatBlock", false, "blockquote");
  if (block === "insertUnorderedList") document.execCommand("insertUnorderedList", false);
});
$("#text-color").addEventListener("input", event => {
  const selection = window.getSelection();
  const range = state.editorRange;
  const editor = range?.startContainer.parentElement?.closest(".page-editor");
  if (!editor || !selection) return;
  editor.focus();
  selection.removeAllRanges();
  selection.addRange(range);
  document.execCommand("foreColor", false, event.target.value);
  state.editorRange = selection.rangeCount ? selection.getRangeAt(0).cloneRange() : null;
});
document.addEventListener("selectionchange", () => {
  const selection = window.getSelection();
  if (selection?.rangeCount && selection.anchorNode?.parentElement?.closest(".page-editor")) {
    state.editorRange = selection.getRangeAt(0).cloneRange();
  }
});
$("#avatar-file").addEventListener("change", event => {
  const file = event.target.files[0];
  if (!file) return;
  if (file.size > 1_000_000) { $("#profile-error").textContent = "Choose an image smaller than 1 MB."; event.target.value = ""; return; }
  const reader = new FileReader();
  reader.onload = async () => {
    try {
      const { user } = await api("/profile", {
        method: "PUT",
        body: JSON.stringify({ avatar: reader.result, bio: state.user.bio || "" }),
      });
      state.user = { ...state.user, ...user };
      renderAccount();
      $("#settings-avatar").innerHTML = `<img src="${escapeHTML(user.avatar)}" alt="">`;
      $("#avatar-url").value = "";
      $("#profile-error").textContent = "";
      toast("Your profile picture has been updated.");
    } catch (error) {
      $("#profile-error").textContent = error.message;
      event.target.value = "";
    }
  };
  reader.onerror = () => {
    $("#profile-error").textContent = "The selected image could not be read.";
    event.target.value = "";
  };
  reader.readAsDataURL(file);
});
$("#avatar-url").addEventListener("input", event => {
  if (event.target.value) $("#settings-avatar").innerHTML = `<img src="${escapeHTML(event.target.value)}" alt="">`;
});
$("#profile-form").addEventListener("submit", async event => {
  event.preventDefault();
  const avatar = $("#avatar-url").value.trim() || state.user.avatar || "";
  try {
    const { user } = await api("/profile", { method: "PUT", body: JSON.stringify({
      avatar,
      bio: $("#profile-bio").value,
      collection_name: $("#collection-name").value,
    }) });
    state.user = { ...state.user, ...user };
    renderAccount();
    $("#settings-avatar").innerHTML = user.avatar ? `<img src="${escapeHTML(user.avatar)}" alt="">` : "✧";
    $("#settings-dialog").close();
    toast("Your profile and collection name are updated.");
  } catch (error) { $("#profile-error").textContent = error.message; }
});

$("#settings-logout").addEventListener("click", signOut);
$("#open-delete-account").addEventListener("click", openDeleteAccount);
$("#delete-account-form").addEventListener("submit", async event => {
  event.preventDefault();
  if ($("#delete-confirmation").value !== "DELETE") {
    $("#delete-error").textContent = "Type DELETE exactly to confirm.";
    return;
  }
  try {
    await api("/account", {
      method: "DELETE",
      body: JSON.stringify({ password: $("#delete-password").value }),
    });
    state.user = null;
    $("#delete-account-dialog").close();
    renderAccount();
    updateNotificationCount(0);
    showView("home");
    updateCount();
    toast("Your account and saved collection have been deleted.");
  } catch (error) { $("#delete-error").textContent = error.message; }
});

async function start() {
  const signature = $("#intro-signature-path");
  if (signature) {
    const flourishes = [
      "M8 37C18 27 22 12 27 15c7 4-9 24-5 24 5 0 12-17 16-17 5 0-5 16-1 17 6 1 11-14 16-14 6 0-3 13 2 14 9 2 12-14 18-14 6 0-1 12 5 13 8 2 13-9 20-10 7-1 10 6 17 2 7-4 12-7 18-6",
      "M7 34C17 35 20 19 25 18c7-1-2 17 2 18 5 1 10-13 15-13 5 0-3 14 2 14 6 0 11-17 17-17 6 0-1 15 4 16 6 1 11-11 17-11 7 0 10 8 17 5 7-3 12-7 20-6",
      "M8 38C15 28 22 21 27 22c6 1-7 15-2 17 4 2 12-15 17-14 5 1-2 13 3 14 6 1 10-15 16-15 6 0 0 13 5 14 6 1 10-10 16-10 7 0 10 8 17 5 6-2 12-7 20-6",
      "M8 36C16 32 21 15 27 17c7 2-6 21-1 22 4 1 11-16 16-15 5 1-1 14 4 15 6 1 11-16 17-15 5 1 0 13 5 14 7 1 12-12 18-11 8 0 10 8 17 5 7-3 12-7 20-6"
    ];
    signature.setAttribute("d", flourishes[Math.floor(Math.random() * flourishes.length)]);
    const length = signature.getTotalLength();
    signature.style.strokeDasharray = `${length}`;
    signature.style.strokeDashoffset = `${length}`;
    requestAnimationFrame(() => signature.classList.add("writing"));
  }
  await new Promise(resolve => setTimeout(resolve, 1150));
  $("#intro").classList.add("out");
  $("#app").hidden = false;
  setTimeout(() => $("#intro").remove(), 800);
  addEditor();
  await Promise.all([refreshUser(), loadBooks()]);
  window.setInterval(() => {
    refreshNotifications(true).catch(error => console.error("Could not refresh notifications.", error));
  }, 30000);
}
start().catch(error => { console.error(error); toast(error.message); });
