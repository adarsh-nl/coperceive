# SPDX-License-Identifier: Apache-2.0
"""Annotation patches: edits to a scene's boxes, kept in a file beside the scenes.

``format`` checks the patch document and replays its undo and redo log, ``apply``
applies a patch to a scene in memory, ``propagate`` holds the geometry that
carries a box to another agent or between two keyframes of a track, ``plan`` says which
boxes a copy or a fill would add and why others cannot be added, ``suggest`` says the same
of the boxes a run predicted, ``queue`` lists where the agents' boxes disagree in the order to
review it, and ``files`` decides where a patch file is kept, starts one
and writes a patched copy of a scene into a new folder. Nothing here changes a scene on
disk. The guide is ``docs/guides/annotation-patches.md``.
"""
