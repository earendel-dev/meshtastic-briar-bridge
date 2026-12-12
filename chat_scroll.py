"""Refresh plain-text chat snapshots without moving an active reader."""


def update_transcript(widget, text, context=None):
    """Follow new text only at the bottom or after an explicit conversation change."""
    same_context = getattr(widget, '_chat_scroll_context', object()) == context
    if same_context and widget.toPlainText() == text:
        return
    bar = widget.verticalScrollBar()
    position = bar.value()
    follow = not same_context or position >= bar.maximum() - 1
    widget.setPlainText(text)
    widget._chat_scroll_context = context
    bar.setValue(bar.maximum() if follow else position)
