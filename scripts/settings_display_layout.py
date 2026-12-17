"""Draggable display layout in Hyprland's logical coordinate space."""
from itertools import combinations


def logical_size(monitor):
    width, height = monitor['width'], monitor['height']
    if monitor.get('transform', 0) % 2:
        width, height = height, width
    scale = monitor.get('scale') or 1
    return round(width / scale), round(height / scale)


def overlaps(a, b):
    x, y, w, h = a
    ox, oy, ow, oh = b
    return x < ox + ow and x + w > ox and y < oy + oh and y + h > oy


def snap_position(rect, others, distance):
    x, y, width, height = rect
    x_offsets, y_offsets = [], []
    for ox, oy, ow, oh in others:
        if y + height >= oy - distance and oy + oh >= y - distance:
            x_offsets.extend((ox - x - width, ox + ow - x, ox - x, ox + ow - x - width))
        if x + width >= ox - distance and ox + ow >= x - distance:
            y_offsets.extend((oy - y - height, oy + oh - y, oy - y, oy + oh - y - height))

    def nearest(offsets):
        return min((offset for offset in offsets if abs(offset) <= distance),
                   key=abs, default=0)

    return x + nearest(x_offsets), y + nearest(y_offsets)


def build_layout(app, box, monitors):
    from gi.repository import Gdk, Gtk
    from desktop_appearance import rgb

    card = app.section(box, 'Arrange displays')
    positions = {m['name']: (m['x'], m['y']) for m in monitors}
    initial = positions.copy()
    sizes = {m['name']: logical_size(m) for m in monitors}
    labels = {m['name']: app.backend.display_name(m) for m in monitors}
    area = Gtk.DrawingArea(content_height=190, hexpand=True)
    area.set_tooltip_text('Drag displays to arrange them. Hold Shift to move freely.')
    card.append(area)
    dragging = None

    def rect(name):
        return (*positions[name], *sizes[name])

    def viewport():
        x1 = min(x for x, _ in positions.values())
        y1 = min(y for _, y in positions.values())
        x2 = max(x + sizes[name][0] for name, (x, _) in positions.items())
        y2 = max(y + sizes[name][1] for name, (_, y) in positions.items())
        scale = min(max(1, area.get_width() - 44) / max(1, x2 - x1),
                    max(1, area.get_height() - 44) / max(1, y2 - y1))
        return (area.get_width() - (x2 + x1) * scale) / 2, (area.get_height() - (y2 + y1) * scale) / 2, scale

    def draw(_area, cr, _width, _height):
        x0, y0, scale = dragging[2] if dragging else viewport()
        ink = rgb(app.palette['fg'])
        accent = rgb(app.palette['primary'])
        for name in positions:
            lx, ly, lw, lh = rect(name)
            x, y, w, h = x0 + lx * scale, y0 + ly * scale, lw * scale, lh * scale
            cr.rectangle(x, y, w, h)
            cr.set_source_rgba(*accent, .24 if dragging and dragging[0] == name else .12)
            cr.fill_preserve()
            cr.set_source_rgba(*accent, .90)
            cr.set_line_width(1.5)
            cr.stroke()
            if w >= 30 and h >= 22:
                cr.save()
                cr.rectangle(x + 3, y, w - 6, h)
                cr.clip()
                cr.set_font_size(13)
                label = labels[name]
                extent = cr.text_extents(label)
                if extent.width > w - 8:
                    label = name
                    extent = cr.text_extents(label)
                cr.move_to(x + (w - extent.width) / 2 - extent.x_bearing,
                           y + (h - extent.height) / 2 - extent.y_bearing)
                cr.set_source_rgb(*ink)
                cr.show_text(label)
                cr.restore()

    def apply():
        rules = {}
        originals = []
        for m in monitors:
            name = m['name']
            mode = f"{m['width']}x{m['height']}@{m['refreshRate']:g}"
            originals.append(f"{name},{mode},{m['x']}x{m['y']},{m['scale']},transform,{m.get('transform', 0)}")
            x, y = positions[name]
            rules[name] = f"{name},{mode},{x}x{y},{m['scale']},transform,{m.get('transform', 0)}"
        app.preview_display(rules, originals)

    apply_button = app.button('Apply layout', apply, True)
    apply_button.set_sensitive(False)
    app.row(card, 'Display layout', 'Drag to arrange. Hold Shift to move freely.', apply_button)
    area.set_draw_func(draw)
    if len(monitors) < 2:
        return

    gesture = Gtk.GestureDrag(button=1)

    def start(_gesture, x, y):
        nonlocal dragging
        frame = viewport()
        x0, y0, scale = frame
        x, y = (x - x0) / scale, (y - y0) / scale
        for name in reversed(positions):
            rx, ry, rw, rh = rect(name)
            if rx <= x < rx + rw and ry <= y < ry + rh:
                dragging = name, positions[name], frame
                app.display_layout_editing = True
                area.queue_draw()
                break

    def move(controller, dx, dy):
        if not dragging:
            return
        name, (x, y), (_, _, scale) = dragging
        x, y = x + dx / scale, y + dy / scale
        if not controller.get_current_event_state() & Gdk.ModifierType.SHIFT_MASK:
            x, y = snap_position((x, y, *sizes[name]), [rect(other) for other in positions if other != name], 7 / scale)
        positions[name] = round(x), round(y)
        area.queue_draw()

    def finish(controller, dx, dy):
        nonlocal dragging
        if dragging:
            move(controller, dx, dy)
            name, original, _ = dragging
            if any(overlaps(rect(a), rect(b)) for a, b in combinations(positions, 2)):
                positions[name] = original
            dragging = None
            app.display_layout_editing = positions != initial
            apply_button.set_sensitive(app.display_layout_editing)
            area.queue_draw()

    def cancel(*_):
        nonlocal dragging
        if dragging:
            name, original, _ = dragging
            positions[name] = original
            dragging = None
            app.display_layout_editing = positions != initial
            area.queue_draw()

    gesture.connect('cancel', cancel)
    gesture.connect('drag-begin', start)
    gesture.connect('drag-update', move)
    gesture.connect('drag-end', finish)
    area.add_controller(gesture)
