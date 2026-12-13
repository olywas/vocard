;(() => {
    const blockOrder = ["deck", "tuning", "effects", "transition", "eq"]
    const columns = 16
    const minWidth = 6
    const maxWidth = 10
    const heightStep = 32
    const maxHeight = 680
    const initialized = new WeakSet()

    function normalizeLayout(value) {
        const order = Array.isArray(value?.order) ? value.order.filter(id => blockOrder.includes(id)) : []
        const widths = {}
        const heights = {}
        for (const id of blockOrder) {
            const width = value?.widths?.[id]
            const height = value?.heights?.[id]
            if (Number.isInteger(width) && width >= minWidth && width <= maxWidth) widths[id] = width
            if (Number.isInteger(height) && height > 0 && height <= maxHeight) heights[id] = height
        }
        return {
            order: [...new Set([...order, ...blockOrder])],
            full: blockOrder.filter(id => id !== "eq" && Array.isArray(value?.full) && value.full.includes(id)),
            widths,
            heights,
        }
    }

    function placeBlocks(layout, expanded) {
        const placements = new Map()
        const fullWidth = id => id === "eq" || layout.full.includes(id) || (expanded && id === "transition")
        let row = 1
        for (let index = 0; index < layout.order.length;) {
            const left = layout.order[index++]
            if (fullWidth(left)) {
                placements.set(left, { column: 1, width: columns, row: row++, rows: 1, group: [left] })
                continue
            }

            const right = []
            const limit = left === "deck" ? 3 : 1
            while (right.length < limit && index < layout.order.length && !fullWidth(layout.order[index])) {
                right.push(layout.order[index++])
            }
            const group = [left, ...right]
            const customRight = right.find(id => layout.widths[id])
            const leftWidth = layout.widths[left] ?? (customRight ? columns - layout.widths[customRight] : 7)
            const rows = Math.max(1, right.length)
            placements.set(left, { column: 1, width: leftWidth, row, rows, group })
            right.forEach((id, offset) => placements.set(id, {
                column: leftWidth + 1,
                width: columns - leftWidth,
                row: row + offset,
                rows: 1,
                group,
            }))
            row += rows
        }
        return placements
    }

    function move(layout, id, to) {
        const order = layout.order.slice()
        const from = order.indexOf(id)
        if (to < 0 || to >= order.length || from === to) return layout
        order.splice(from, 1)
        order.splice(to, 0, id)
        return { ...layout, order }
    }

    function resize(layout, id, slot, widthChange, height) {
        if (!widthChange && height === undefined) return layout
        const result = { ...layout }
        if (widthChange) {
            const fromFull = slot.width === columns
            const width = fromFull
                ? (layout.widths[id] ?? maxWidth) + widthChange + 1
                : slot.width + widthChange
            result.full = layout.full.filter(item => item !== id)
            if ((fromFull && widthChange > 0) || width > maxWidth) {
                result.full.push(id)
                if (!fromFull) result.widths = { ...layout.widths, [id]: slot.width }
            } else {
                result.widths = { ...layout.widths }
                for (const peer of slot.group) delete result.widths[peer]
                result.widths[id] = Math.max(minWidth, width)
            }
        }
        if (height !== undefined) {
            result.heights = { ...layout.heights }
            const nextHeight = Math.round(Math.min(maxHeight, height))
            if (nextHeight > 0) result.heights[id] = nextHeight
            else delete result.heights[id]
        }
        return result
    }

    window.initDjLayout = function initDjLayout(page) {
        const grid = page?.querySelector(".dj-grid")
        const edit = page?.querySelector("[data-dj-edit]")
        const reset = page?.querySelector("[data-dj-reset]")
        if (!grid || !edit || !reset || initialized.has(page)) return

        const blocks = new Map(Array.from(grid.children, node => [node.dataset.djBlock, node]))
        if (!blockOrder.every(id => blocks.has(id))) return
        initialized.add(page)

        const doc = page.ownerDocument
        const isPolish = doc.documentElement.lang.toLowerCase().startsWith("pl")
        const label = (name, polish, english) => page.dataset[name] || (isPolish ? polish : english)
        const moveLabel = label("djMoveLabel", "Przenieś blok", "Move block")
        const resizeLabel = label("djResizeLabel", "Zmień rozmiar", "Resize block")
        const moveHelp = label("djMoveHelp",
            "Przeciągnij lub użyj strzałek. Możesz też wybrać ten uchwyt, a potem uchwyt bloku docelowego.",
            "Drag or use the arrow keys. You can also select this handle, then the destination block’s handle.")
        const resizeHelp = label("djResizeHelp",
            "Przeciągnij w bok lub użyj strzałek w lewo i w prawo, aby zmienić szerokość. Przeciągnij w pionie lub użyj strzałek w górę i w dół, aby zmienić wysokość.",
            "Drag sideways or use the left and right arrows to change width. Drag vertically or use the up and down arrows to change height.")
        const key = page.dataset.djUser ? `vocard.dj-layout.v1.${page.dataset.djUser}` : null
        const transition = blocks.get("transition")
        const isExpanded = () => transition.classList.contains("is-expanded")
        const isNarrow = () => window.getComputedStyle(grid).getPropertyValue("--dj-grid-columns").trim() === "1"
        const canChangeWidth = id => id !== "eq" && !(id === "transition" && isExpanded()) && !isNarrow()
        const controls = new Map()
        const defaultLayout = JSON.stringify(normalizeLayout())
        let layout = normalizeLayout()
        let placements
        let expanded = isExpanded()
        let editing = false
        let gesture
        let selected
        let dropTarget
        let ignoredClick
        let status

        function storageError(operation) {
            const code = operation === "read" ? "DJ_LAYOUT_READ_INVALID_PREFERENCE" : "DJ_LAYOUT_WRITE_UNAVAILABLE"
            const reference = window.crypto?.randomUUID?.() ?? Date.now().toString(36)
            const message = operation === "read"
                ? label("djReadError", "Zapisany układ jest uszkodzony. Przywrócono widok domyślny.",
                    "The saved layout is invalid. The default view has been restored.")
                : label("djWriteError", "Nie udało się zapisać układu. Sprawdź ustawienia danych witryn w przeglądarce.",
                    "The layout could not be saved. Check your browser’s site data settings.")
            if (!status) {
                status = doc.createElement("p")
                status.className = "dj-layout-status"
                status.setAttribute("role", "status")
                page.prepend(status)
            }
            status.textContent = `${message} (${code} · ${reference})`
            console.warn(code, { reference, time: new Date().toISOString(), component: "dj-layout", operation })
        }

        if (key) {
            const saved = preferences.getItem(key)
            if (saved !== null) {
                try {
                    layout = normalizeLayout(JSON.parse(saved))
                } catch {
                    storageError("read")
                }
            }
        }

        function render() {
            placements = placeBlocks(layout, expanded)
            const focused = doc.activeElement
            for (const [index, id] of layout.order.entries()) {
                const block = blocks.get(id)
                const atIndex = grid.children[index]
                if (block !== atIndex) grid.insertBefore(block, atIndex ?? null)
                const slot = placements.get(id)
                block.style.setProperty("--dj-grid-column", `${slot.column} / span ${slot.width}`)
                block.style.setProperty("--dj-grid-row", `${slot.row} / span ${slot.rows}`)
                const height = layout.heights[id]
                if (height) block.style.setProperty("--dj-block-height", `${height}px`)
                else block.style.removeProperty("--dj-block-height")

                const { resizeHandle } = controls.get(id)
                const widthLabel = slot.width === columns
                    ? label("djSizeFull", "Pełna szerokość", "Full width")
                    : label("djSizeHalf", "Część szerokości", "Partial width")
                const heightHelp = label("djHeightHelp",
                    "Przeciągnij w pionie lub użyj strzałek w górę i w dół. Kliknij, aby przywrócić wysokość domyślną.",
                    "Drag vertically or use the up and down arrows. Select to restore the default height.")
                resizeHandle.title = canChangeWidth(id) ? `${widthLabel}. ${resizeHelp}` : heightHelp
                resizeHandle.setAttribute("aria-description", resizeHandle.title)
            }
            if (focused && focused !== doc.activeElement && grid.contains(focused)) focused.focus({ preventScroll: true })
            reset.hidden = !editing && JSON.stringify(layout) === defaultLayout
        }

        function save() {
            if (!key) return
            const value = JSON.stringify(layout)
            preferences.setItem(key, value)
            if (preferences.getItem(key) !== value) storageError("write")
            else if (status) status.textContent = ""
        }

        function highlight(id) {
            blocks.get(dropTarget)?.classList.remove("is-dj-drop-target")
            dropTarget = id
            blocks.get(id)?.classList.add("is-dj-drop-target")
        }

        function select(id) {
            controls.get(selected)?.moveHandle.setAttribute("aria-pressed", "false")
            selected = id
            controls.get(id)?.moveHandle.setAttribute("aria-pressed", "true")
        }

        function continueGesture(event) {
            if (event.pointerId !== gesture?.pointerId) return
            const x = event.clientX - gesture.x
            const y = event.clientY - gesture.y
            if (!gesture.dragging && Math.max(Math.abs(x), Math.abs(y)) < 6) return
            gesture.dragging = true
            const { id, kind, before, slot } = gesture
            if (kind === "move") {
                const underPointer = doc.elementFromPoint(event.clientX, event.clientY)?.closest("[data-dj-block]")
                const target = underPointer?.dataset.djBlock
                highlight(target !== id && blocks.get(target) === underPointer ? target : undefined)
                return
            }

            const width = gesture.canChangeWidth ? Math.round(x / gesture.columnWidth) : 0
            layout = resize(before, id, slot, width, Math.abs(y) >= 6 ? gesture.height + y : undefined)
            render()
        }

        function endGesture(accept) {
            if (!gesture) return
            const { id, kind, before, handle, pointerId, dragging } = gesture
            gesture = undefined
            if (handle.hasPointerCapture(pointerId)) handle.releasePointerCapture(pointerId)
            if (!dragging) return
            ignoredClick = handle
            blocks.get(id).classList.remove("is-dj-dragging")
            if (!accept) layout = before
            else if (kind === "move" && dropTarget) layout = move(layout, id, layout.order.indexOf(dropTarget))
            highlight()
            render()
            if (layout !== before) save()
        }

        function handlePointer(handle, id, kind) {
            handle.addEventListener("pointerdown", event => {
                ignoredClick = undefined
                if (!editing || !event.isPrimary || event.button !== 0 || gesture) return
                const block = blocks.get(id)
                gesture = {
                    handle, id, kind, pointerId: event.pointerId, x: event.clientX, y: event.clientY,
                    before: layout, slot: placements.get(id), height: block.getBoundingClientRect().height,
                    columnWidth: Math.max(1, grid.getBoundingClientRect().width / columns),
                    canChangeWidth: canChangeWidth(id), dragging: false,
                }
                handle.setPointerCapture(event.pointerId)
            })
            handle.addEventListener("pointermove", event => {
                continueGesture(event)
                if (gesture?.dragging) blocks.get(id).classList.add("is-dj-dragging")
            })
            handle.addEventListener("pointerup", event => {
                if (event.pointerId !== gesture?.pointerId) return
                continueGesture(event)
                endGesture(true)
            })
            for (const type of ["pointercancel", "lostpointercapture"]) {
                handle.addEventListener(type, event => {
                    if (event.pointerId === gesture?.pointerId) endGesture(false)
                })
            }
        }

        function createHandle(id, kind, caption, symbol) {
            const button = doc.createElement("button")
            button.type = "button"
            button.dataset[kind === "move" ? "djMove" : "djResize"] = ""
            const heading = blocks.get(id).querySelector("h2, h3")?.textContent.trim()
            button.setAttribute("aria-label", heading ? `${caption}: ${heading}` : caption)
            const icon = doc.createElement("span")
            icon.className = "material-symbols-outlined"
            icon.textContent = symbol
            icon.setAttribute("aria-hidden", "true")
            button.append(icon)
            handlePointer(button, id, kind)
            return button
        }

        function commit(next) {
            if (next === layout) return
            layout = next
            render()
            save()
        }

        function allowClick(handle, event) {
            const allowed = editing && !gesture && !(ignoredClick === handle && event.detail > 0)
            ignoredClick = undefined
            return allowed
        }

        const steps = { ArrowUp: -1, ArrowLeft: -1, ArrowDown: 1, ArrowRight: 1 }
        function keyStep(event) {
            if (!editing) return 0
            if (event.key === "Escape") {
                endGesture(false)
                select(undefined)
            }
            const delta = steps[event.key]
            if (delta) event.preventDefault()
            return gesture ? 0 : (delta ?? 0)
        }

        for (const id of blockOrder) {
            const block = blocks.get(id)
            const toolbar = doc.createElement("div")
            toolbar.className = "dj-layout-controls"
            toolbar.hidden = true
            const moveHandle = createHandle(id, "move", moveLabel, "drag_indicator")
            moveHandle.title = moveHelp
            moveHandle.setAttribute("aria-description", moveHelp)
            moveHandle.setAttribute("aria-pressed", "false")
            const resizeHandle = createHandle(id, "resize", resizeLabel, "open_in_full")
            toolbar.append(moveHandle, resizeHandle)
            block.prepend(toolbar)
            controls.set(id, { toolbar, moveHandle, resizeHandle })

            moveHandle.addEventListener("click", event => {
                if (!allowClick(moveHandle, event)) return
                const source = selected
                select(source ? undefined : id)
                if (source && source !== id) commit(move(layout, source, layout.order.indexOf(id)))
            })
            moveHandle.addEventListener("keydown", event => {
                const delta = keyStep(event)
                if (delta) commit(move(layout, id, layout.order.indexOf(id) + delta))
            })
            resizeHandle.addEventListener("click", event => {
                if (!allowClick(resizeHandle, event)) return
                const slot = placements.get(id)
                if (canChangeWidth(id)) commit(resize(layout, id, slot, slot.width === columns ? -1 : columns))
                else if (layout.heights[id]) commit(resize(layout, id, slot, 0, 0))
            })
            resizeHandle.addEventListener("keydown", event => {
                const delta = keyStep(event)
                if (!delta) return
                const slot = placements.get(id)
                const vertical = event.key === "ArrowUp" || event.key === "ArrowDown"
                const width = !vertical && canChangeWidth(id) ? delta : 0
                const height = vertical ? (layout.heights[id] ?? block.getBoundingClientRect().height) + delta * heightStep : undefined
                commit(resize(layout, id, slot, width, height))
            })
        }

        function setEditing(active) {
            endGesture(false)
            select(undefined)
            editing = active
            page.classList.toggle("is-dj-editing", active)
            edit.setAttribute("aria-pressed", String(active))
            for (const { toolbar } of controls.values()) toolbar.hidden = !active
            render()
        }

        edit.addEventListener("click", () => setEditing(!editing))
        reset.addEventListener("click", () => {
            endGesture(false)
            select(undefined)
            commit(normalizeLayout())
            if (reset.hidden && doc.activeElement === reset) edit.focus({ preventScroll: true })
        })
        new window.MutationObserver(() => {
            const next = isExpanded()
            if (next === expanded) return
            endGesture(false)
            expanded = next
            render()
        }).observe(transition, { attributes: true, attributeFilter: ["class"] })
        setEditing(false)
    }
})()
