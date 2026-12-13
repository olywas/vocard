const assert = require("node:assert/strict")
const fs = require("node:fs")
const test = require("node:test")
const vm = require("node:vm")

const scriptPath = "src/dashboard/assets/js/dj-layout.js"
const utils = fs.readFileSync("src/dashboard/assets/js/utils.js", "utf8")
const ids = ["deck", "tuning", "effects", "transition", "eq"]

function panel({ user = "1234", storage = new Map(), narrow = false } = {}) {
    let hit, onMutation
    const document = {
        documentElement: { lang: "pl" },
        createElement: tag => new Element(tag),
        elementFromPoint: () => hit,
    }

    class Element {
        constructor(tag) {
            this.tagName = tag.toUpperCase()
            this.ownerDocument = document
            this.children = []
            this.dataset = {}
            this.attributes = new Map()
            this.values = new Map()
            this.listeners = new Map()
            const classes = new Set()
            this.classList = {
                contains: name => classes.has(name),
                add: name => classes.add(name),
                remove: name => classes.delete(name),
                toggle: (name, value) => (value ? classes.add(name) : classes.delete(name)),
            }
            this.style = {
                setProperty: (name, value) => this.values.set(name, value),
                removeProperty: name => this.values.delete(name),
            }
        }

        get textContent() { return this.text || "" }
        set textContent(value) { this.text = value }
        setAttribute(name, value) { this.attributes.set(name, String(value)) }
        getAttribute(name) { return this.attributes.get(name) }
        addEventListener(name, callback) { this.listeners.set(name, callback) }
        emit(name, event = {}) {
            this.listeners.get(name)?.({
                target: this, preventDefault() {}, pointerId: 1, button: 0, isPrimary: true,
                clientX: 0, clientY: 0, ...event,
            })
        }
        setPointerCapture() {}
        releasePointerCapture() {}
        hasPointerCapture() { return true }
        focus() { document.activeElement = this }
        contains(node) { return node === this || this.children.some(child => child.contains(node)) }
        getBoundingClientRect() { return { width: 800, height: 100 } }
        matches(selector) {
            if (selector === ".dj-grid") return this === grid
            if (selector === "h2" || selector === "h3") return this.tagName.toLowerCase() === selector
            const name = selector.match(/^\[data-dj-([a-z]+)\]$/)?.[1]
            return name && `dj${name[0].toUpperCase()}${name.slice(1)}` in this.dataset
        }
        closest(selector) { return this.matches(selector) ? this : this.parentElement?.closest(selector) }
        querySelector(selector) {
            const selectors = selector.split(",").map(value => value.trim())
            const find = node => {
                for (const child of node.children) {
                    if (selectors.some(value => child.matches(value))) return child
                    const match = find(child)
                    if (match) return match
                }
            }
            return find(this)
        }
        append(...nodes) { nodes.forEach(node => this.insertBefore(node, null)) }
        prepend(node) { this.insertBefore(node, this.children[0] ?? null) }
        insertBefore(node, before) {
            if (node.parentElement) {
                const siblings = node.parentElement.children
                siblings.splice(siblings.indexOf(node), 1)
            }
            this.children.splice(before ? this.children.indexOf(before) : this.children.length, 0, node)
            node.parentElement = this
        }
    }

    const page = new Element("section")
    const grid = new Element("div")
    const edit = new Element("button")
    const reset = new Element("button")
    page.dataset.djUser = user
    edit.dataset.djEdit = ""
    reset.dataset.djReset = ""
    page.append(edit, reset, grid)
    const blocks = new Map(ids.map(id => {
        const block = new Element("section")
        const heading = new Element("h2")
        heading.textContent = id
        block.dataset.djBlock = id
        block.append(heading)
        grid.append(block)
        return [id, block]
    }))
    const view = {
        MutationObserver: class {
            constructor(callback) { onMutation = callback }
            observe() {}
        },
        getComputedStyle: () => ({ getPropertyValue: () => narrow ? "1" : "16" }),
    }
    const context = {
        console, window: view,
        localStorage: {
            getItem: key => storage.get(key) ?? null,
            setItem: (key, value) => storage.set(key, value),
        },
    }
    vm.runInNewContext(utils, context)
    if (fs.existsSync(scriptPath)) vm.runInNewContext(fs.readFileSync(scriptPath, "utf8"), context)
    assert.equal(typeof view.initDjLayout, "function", "DJ layout must initialize through its dashboard entry point")
    view.initDjLayout(page)
    return {
        edit, reset, storage,
        order: () => grid.children.map(node => node.dataset.djBlock),
        position: id => {
            const style = blocks.get(id).values
            return [style.get("--dj-grid-column"), style.get("--dj-grid-row")]
        },
        height: id => blocks.get(id).values.get("--dj-block-height"),
        handle: (id, name) => blocks.get(id).querySelector(`[data-dj-${name}]`),
        expand(expanded) {
            blocks.get("transition").classList.toggle("is-expanded", expanded)
            onMutation()
        },
        target(id) { hit = blocks.get(id) },
    }
}

test("the default deck spans three rows and the equalizer spans both columns", () => {
    const ui = panel()
    assert.deepEqual(ui.position("deck"), ["1 / span 7", "1 / span 3"])
    assert.deepEqual(ui.position("tuning"), ["8 / span 9", "1 / span 1"])
    assert.deepEqual(ui.position("transition"), ["8 / span 9", "3 / span 1"])
    assert.deepEqual(ui.position("eq"), ["1 / span 16", "4 / span 1"])
})

test("the expanded transition takes a full row without moving the equalizer ahead of it", () => {
    const ui = panel()
    ui.expand(true)
    assert.deepEqual(ui.position("deck"), ["1 / span 7", "1 / span 2"])
    assert.deepEqual(ui.position("transition"), ["1 / span 16", "3 / span 1"])
    assert.deepEqual(ui.position("eq"), ["1 / span 16", "4 / span 1"])
    ui.expand(false)
    assert.deepEqual(ui.position("transition"), ["8 / span 9", "3 / span 1"])
})

test("keyboard editing changes the width split and height without moving blocks", () => {
    const ui = panel()
    const resize = ui.handle("deck", "resize")
    resize.emit("keydown", { key: "ArrowRight" })
    assert.deepEqual(ui.position("deck"), ["1 / span 7", "1 / span 3"])
    ui.edit.emit("click")
    resize.emit("keydown", { key: "ArrowRight" })
    resize.emit("keydown", { key: "ArrowDown" })
    assert.deepEqual(ui.position("deck"), ["1 / span 8", "1 / span 3"])
    assert.deepEqual(ui.position("tuning"), ["9 / span 8", "1 / span 1"])
    assert.equal(ui.height("deck"), "132px")
    assert.deepEqual(ui.order(), ids)
})

test("a completed drag saves the new order for that account and reset restores defaults", () => {
    const ui = panel()
    ui.edit.emit("click")
    const handle = ui.handle("transition", "move")
    handle.emit("pointerdown")
    ui.target("tuning")
    handle.emit("pointermove", { clientY: 70 })
    assert.deepEqual(ui.order(), ids)
    handle.emit("pointerup", { clientY: 70 })
    const changed = ["deck", "transition", "tuning", "effects", "eq"]
    assert.deepEqual(ui.order(), changed)
    const restored = panel({ storage: ui.storage })
    assert.deepEqual(restored.order(), changed)
    assert.deepEqual(panel({ user: "4321", storage: ui.storage }).order(), ids)
    restored.reset.emit("click")
    assert.deepEqual(panel({ storage: ui.storage }).order(), ids)
})

test("a canceled gesture restores an unchanged layout", () => {
    const ui = panel()
    ui.edit.emit("click")
    const resize = ui.handle("deck", "resize")
    resize.emit("pointerdown")
    resize.emit("pointermove", { clientY: 64 })
    assert.equal(ui.height("deck"), "164px")
    resize.emit("pointercancel")
    assert.equal(ui.height("deck"), undefined)
    assert.equal(ui.storage.size, 0)
})

test("a key pressed during resize cannot persist the temporary height after cancellation", () => {
    const ui = panel()
    ui.edit.emit("click")
    const resize = ui.handle("deck", "resize")
    resize.emit("pointerdown")
    resize.emit("pointermove", { clientY: 64 })
    resize.emit("keydown", { key: "ArrowDown" })
    resize.emit("pointercancel")
    assert.equal(ui.height("deck"), undefined)
    assert.equal(panel({ storage: ui.storage }).height("deck"), undefined)
})

test("activation of another handle during resize cannot persist the temporary layout", () => {
    const ui = panel()
    ui.edit.emit("click")
    const resize = ui.handle("deck", "resize")
    resize.emit("pointerdown")
    resize.emit("pointermove", { clientY: 64 })
    ui.handle("effects", "resize").emit("click")
    resize.emit("keydown", { key: "Escape" })
    assert.equal(ui.height("deck"), undefined)
    const restored = panel({ storage: ui.storage })
    assert.equal(restored.height("deck"), undefined)
    assert.deepEqual(restored.position("effects"), ["8 / span 9", "2 / span 1"])
})

test("the resize button can fill a row and return to the last partial width", () => {
    const ui = panel()
    ui.edit.emit("click")
    const handle = ui.handle("deck", "resize")
    handle.emit("keydown", { key: "ArrowRight" })
    handle.emit("click")
    assert.deepEqual(ui.position("deck"), ["1 / span 16", "1 / span 1"])
    handle.emit("click")
    assert.deepEqual(ui.position("deck"), ["1 / span 8", "1 / span 3"])
})

test("a full-width block's resize button can restore natural height", () => {
    const ui = panel()
    ui.edit.emit("click")
    const handle = ui.handle("eq", "resize")
    handle.emit("keydown", { key: "ArrowDown" })
    assert.equal(ui.height("eq"), "132px")
    handle.emit("click")
    assert.equal(ui.height("eq"), undefined)
    assert.deepEqual(ui.position("eq"), ["1 / span 16", "4 / span 1"])
})

test("touch-friendly click controls reorder blocks without a drag", () => {
    const ui = panel()
    ui.edit.emit("click")
    const source = ui.handle("deck", "move")
    source.emit("click")
    assert.equal(source.getAttribute("aria-pressed"), "true")
    ui.handle("transition", "move").emit("click")
    assert.equal(source.getAttribute("aria-pressed"), "false")
    assert.deepEqual(ui.order(), ["tuning", "effects", "transition", "deck", "eq"])
})

test("the narrow view saves height and order edits while retaining the desktop width", () => {
    const desktop = panel()
    desktop.edit.emit("click")
    desktop.handle("deck", "resize").emit("keydown", { key: "ArrowRight" })
    const ui = panel({ storage: desktop.storage, narrow: true })
    ui.edit.emit("click")
    ui.handle("deck", "resize").emit("keydown", { key: "ArrowLeft" })
    ui.handle("deck", "resize").emit("keydown", { key: "ArrowDown" })
    ui.handle("tuning", "move").emit("keydown", { key: "ArrowUp" })
    const restored = panel({ storage: desktop.storage })
    assert.deepEqual(restored.order(), ["tuning", "deck", "effects", "transition", "eq"])
    assert.equal(restored.height("deck"), "132px")
    assert.deepEqual(restored.position("deck"), ["9 / span 8", "1 / span 1"])
})

test("a damaged saved layout cannot remove blocks or inject grid values", () => {
    const ui = panel()
    ui.edit.emit("click")
    ui.handle("deck", "resize").emit("keydown", { key: "ArrowRight" })
    const [key] = ui.storage.keys()
    ui.storage.set(key, JSON.stringify({
        order: ["transition", "transition", "unknown", "__proto__"],
        widths: { deck: "1 / span 99", eq: 6 },
        heights: { eq: 9999 },
        full: ["unknown"],
    }))
    const restored = panel({ storage: ui.storage })
    assert.deepEqual(restored.order(), ["transition", "deck", "tuning", "effects", "eq"])
    assert.deepEqual(restored.position("eq"), ["1 / span 16", "3 / span 1"])
    assert.equal(restored.height("eq"), undefined)
})

test("reordered and resized blocks occupy disjoint cells in either transition state", () => {
    const orders = list => list.length === 0 ? [[]] : list.flatMap(id =>
        orders(list.filter(other => other !== id)).map(rest => [id, ...rest]))
    const defaults = panel()
    defaults.edit.emit("click")
    defaults.handle("deck", "resize").emit("keydown", { key: "ArrowRight" })
    const [key] = defaults.storage.keys()

    for (const order of orders(ids)) {
        const storage = new Map([[key, JSON.stringify({
            order, full: ["effects"], widths: { deck: 10, tuning: 8, transition: 6 },
        })]])
        const ui = panel({ storage })
        for (const expanded of [false, true]) {
            ui.expand(expanded)
            const used = new Set()
            for (const id of order) {
                const [column, row] = ui.position(id).map(value => value.split(" / span ").map(Number))
                assert.ok(column[0] + column[1] <= 17, `block ${id} stays within the grid`)
                if (id === "eq" || id === "effects" || (expanded && id === "transition")) {
                    assert.deepEqual(column, [1, 16])
                }
                for (let x = column[0]; x < column[0] + column[1]; x++) {
                    for (let y = row[0]; y < row[0] + row[1]; y++) {
                        const cell = `${x}:${y}`
                        assert.ok(!used.has(cell), `block ${id} overlaps another block at ${cell}`)
                        used.add(cell)
                    }
                }
            }
        }
    }
})
