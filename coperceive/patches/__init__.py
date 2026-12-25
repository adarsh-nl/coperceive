# SPDX-License-Identifier: Apache-2.0
"""Annotation patches: edits to a scene's boxes, kept in a file beside the scenes.

``format`` checks the patch document and replays its undo and redo log, ``apply``
applies a patch to a scene in memory, ``propagate`` holds the geometry that
carries a box to another agent or between two keyframes of a track, and ``files``
decides where a patch file is kept, starts one and writes a patched copy of a scene
into a new folder. Nothing here changes a scene on disk. The guide is
``docs/guides/annotation-patches.md``.
"""
