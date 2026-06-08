/** Minimal, faithful-enough DOM shim to execute the editor's render code in
 *  Node (no browser, no jsdom dependency). Supports exactly what app/static/js
 *  uses: document.createElement/createTextNode/getElementById, element.append/
 *  replaceChildren, classList, dataset, setAttribute, addEventListener,
 *  textContent, and `instanceof Node`. Installs document/Node/window globals.
 */

class DomNode {}

class TextNode extends DomNode {
  constructor(text) {
    super();
    this.nodeValue = String(text);
  }
  get textContent() {
    return this.nodeValue;
  }
}

class ClassList {
  constructor(owner) {
    this.owner = owner;
    this.set = new Set();
  }
  _sync() {
    this.owner._className = [...this.set].join(" ");
  }
  add(...names) {
    names.forEach((n) => n && this.set.add(n));
    this._sync();
  }
  remove(...names) {
    names.forEach((n) => this.set.delete(n));
    this._sync();
  }
  toggle(name, force) {
    const on = force === undefined ? !this.set.has(name) : force;
    if (on) this.set.add(name);
    else this.set.delete(name);
    this._sync();
    return on;
  }
  contains(name) {
    return this.set.has(name);
  }
}

class Element extends DomNode {
  constructor(tag) {
    super();
    this.tagName = tag.toLowerCase();
    this.children = [];
    this.attributes = {};
    this.listeners = {};
    this.dataset = {};
    this.style = {};
    this.classList = new ClassList(this);
    this._className = "";
    this.value = "";
    this.checked = false;
    this.hidden = false;
    this.disabled = false;
  }
  get className() {
    return this._className;
  }
  set className(v) {
    this._className = v;
    this.classList.set = new Set(String(v).split(/\s+/).filter(Boolean));
  }
  append(...kids) {
    for (const kid of kids) {
      const node = kid instanceof DomNode ? kid : new TextNode(kid);
      node.parentNode = this;
      this.children.push(node);
    }
  }
  replaceChildren(...kids) {
    this.children = [];
    this.append(...kids);
  }
  addEventListener(type, fn) {
    (this.listeners[type] ||= []).push(fn);
  }
  removeEventListener(type, fn) {
    this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn);
  }
  dispatch(type, event = {}) {
    (this.listeners[type] || []).forEach((fn) => fn({ target: this, preventDefault() {}, ...event }));
  }
  setAttribute(key, val) {
    this.attributes[key] = String(val);
  }
  removeAttribute(key) {
    delete this.attributes[key];
  }
  getAttribute(key) {
    return this.attributes[key];
  }
  matches() {
    return false;
  }
  get textContent() {
    return this.children.map((c) => c.textContent).join("");
  }
  set textContent(v) {
    this.children = [new TextNode(v)];
  }
  /** Test helper: depth-first collect elements matching a tag name. */
  findAll(tag, acc = []) {
    for (const child of this.children) {
      if (child instanceof Element) {
        if (child.tagName === tag) acc.push(child);
        child.findAll(tag, acc);
      }
    }
    return acc;
  }
}

const document = {
  createElement: (tag) => new Element(tag),
  createTextNode: (text) => new TextNode(text),
  getElementById: () => null,
};

const window = {
  _listeners: {},
  addEventListener(type, fn) {
    (this._listeners[type] ||= []).push(fn);
  },
  removeEventListener(type, fn) {
    this._listeners[type] = (this._listeners[type] || []).filter((f) => f !== fn);
  },
  confirm: () => true,
  location: { hash: "#/" },
};

globalThis.Node = DomNode;
globalThis.document = document;
globalThis.window = window;
globalThis.Element = Element;

export { document, window, Element, TextNode };
