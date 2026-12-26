"""The window. It shows and collects; everything it does is done by the same functions the command line uses.

state.py    what is being edited, with undo; no GTK in there
work.py     background jobs; nothing slow ever runs on the main loop
desk.py     what the desktop looks like where a theme says nothing, for the preview
scene.py    the small desktop, painted from a theme
preview.py  the widget around it
rows.py     one row for every kind of setting, made from schema.Field
app.py      the application and its window; pages/ has one module per page
"""
