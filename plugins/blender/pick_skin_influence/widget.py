from ui.pick_skin_influence import create_widget as _create_widget


def create_widget(client, log, parent=None):
    return _create_widget(client, log, parent, dcc="blender")
