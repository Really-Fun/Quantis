"""Правки очереди по номерам вхождений, включая повторяющиеся треки."""


def edit(size, current, planned, action, row, *, shuffle, wave):
    order = list(range(size))
    if action == "clear":
        del order[current + 1 :]
    elif action == "remove" and 0 <= row < size:
        order.pop(row)
    elif action in ("up", "down"):
        other = row + (1 if action == "down" else -1)
        if 0 <= row < size and 0 <= other < size:
            order[row], order[other] = order[other], order[row]

    if current in order:
        index = order.index(current)
    elif shuffle and not wave and planned in order:
        index = order.index(planned)
    else:
        index = min(current, len(order) - 1)
    following = order.index(planned) if planned in order else None
    return order, index, following if following != index else None
