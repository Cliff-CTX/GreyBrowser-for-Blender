"""Own World datablock creation, copy-on-edit and cancellation."""

import bpy


class WorldEdit:
    def __init__(self, scene, *, rebuild=False, keep_graph=False, name="GreyBrowser World"):
        self.scene = scene
        self.original = original = scene.world
        self.world = original
        self.preserve_original = bool(rebuild and original and original.is_editable and original.users == 1)
        if rebuild:
            self.world = original.copy() if keep_graph else bpy.data.worlds.new(name)
        elif original is None:
            self.world = bpy.data.worlds.new(name)
        elif not original.is_editable or original.users - int(original.use_fake_user) > 1:
            self.world = original.copy()
        if self.world != original:
            self.world.use_fake_user = False

    def publish(self):
        if self.scene.world != self.world:
            self.scene.world = self.world
        if self.preserve_original:
            self.original.use_fake_user = True

    def discard(self):
        world = self.world
        if world == self.original:
            return
        if self.scene.world == world:
            self.scene.world = self.original
        if not world.users:
            bpy.data.worlds.remove(world)
        self.world = self.original

    def __enter__(self):
        return self.world

    def __exit__(self, exc_type, exc, traceback):
        if exc_type is None:
            try:
                self.publish()
            except Exception:
                self.discard()
                raise
        else:
            self.discard()


def replace_image(scene, node, bitmap):
    with WorldEdit(scene) as world:
        world.node_tree.nodes[node.name].image = bitmap
