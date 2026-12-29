# GreyBrowser for Blender

Browse local material and HDRI libraries in Blender and download textures and HDRIs from Poly Haven.

1. Download the latest `greybrowser_public-<version>.zip` from the [releases page](https://github.com/Cliff-CTX/GreyBrowser-for-Blender/releases).
2. Disable other GreyBrowser editions in this Blender profile before enabling the public edition. The editions share Blender operator names.
3. In Blender 4.5 or later, open **Preferences → Get Extensions → Install from Disk** and select the ZIP.
4. Open the browser with **Shift+Alt+G** or from the **GreyBrowser** tab in the viewport sidebar. Use **Library Folders** from the folder icon in the sidebar, or from GreyBrowser preferences.

The GPU browser opens in a floating window by default in the 3D View. Turn off **Floating Window** in preferences to use the overlay. The sidebar provides shortcuts and material tools.

Enable **Preferences → Interface → Show GreyBrowser in 3D View Header** for a viewport menu with the browser, controls, library folders, and preferences. Press **Shift+Alt+F** in the 3D View to open GreyBrowser Controls.

The dark browser opens in the 3D View or Shader Editor. Drag its title to move it, resize from the lower-right corner, and use **Pin** to keep it open while working in the editor. GreyBrowser remembers its position, size, and pin state. Select a material card to reveal **Apply**, **Add Material**, and **Paste into Active Material**. **Shift+Alt+G** toggles the overlay.

Open the gear beside search for **Browser Settings**. Set thumbnail size and choose **Blender Theme** or **GreyBrowser Theme** for the browser frame and controls. Asset cards stay dark. **Back** returns to the current grid.

Click **i** on a card to inspect the asset. Drag the title or lower-right corner to move or resize the inspector. GreyBrowser remembers its placement. Click **Expand** for a larger preview. Scroll over the image to zoom and drag to pan. **Fit** resets the view.

Click a source image to preview it. Arrow keys cycle through the images. Scroll over the file list to browse more maps, or hover for the filename, resolution, precision and disk size. Click **Material** to return to the sphere. **Double-click a map** to add it as one unconnected image node in the active material or open shader tree. The preview leaves the scene alone. Packed maps stay packed, and normal maps retain their RGB data. In Octane, GreyBrowser picks RGB or Grayscale according to the map.

Use **…** in the inspector for more actions, including available resolutions or backplates. Escape or a click outside dismisses the topmost menu or inspector.

By default, the GPU browser opens in a separate, resizable Blender window from the 3D View. Turn off **Floating Window** at the top of Browser Settings to use the overlay the next time you open GreyBrowser. Use the floating window's title bar to move it. Dismiss it with its close button or press **Shift+Alt+G** again in the 3D View. GreyBrowser closes saved copies of the detached window when a blend file is opened.

The browser’s **…** menu opens Preferences, library tools, and material import mapping. In Poly Haven, use **Local** to see downloaded assets only. Select an online asset and use **Download…** to pick an exact resolution. The browser shows a progress row with **Cancel** while a transfer runs.

Right-click a card to open its GPU action pie. On a material, choose **Mapping Settings** below the center to adjust import settings. Drag a value or click it, type a number and press Enter. In a narrow window the actions appear as a list.

Use **Copy to Clipboard** in the material pie. It uses the same mapping settings as **Paste into Active Material**. Paste in the Shader Editor to place the nodes without a Material Output. Cycles uses a background copy on Blender 5.2 and later. The in-session copy used by older Blender builds and Octane needs an unpinned, top-level Shader Editor, which can be in another workspace.

Open **GreyBrowser Controls** from GreyBrowser or with **Shift+Alt+F** in Object or Mesh Edit Mode. The shortcut activates the tool and opens its panel near the mouse. Drag the title bar to reposition it. The material section shows editable projection, transforms, borders, blend, and displacement. Flat UV shows **U/V** for Size and Offset and **Angle** for rotation. Linked UV Size preserves Z. Use **Preferences → Interface → Material Mapping Style** to choose **Blender Theme** or **GreyBrowser Theme**.

Press a dropdown, move to an option, and release to apply it. You can also click to open the dropdown and click an option separately.

The **World Environment** section shows the active GreyBrowser lighting HDRI and its available **Rotation** and **Strength** controls. It also works without a material selection. World edits apply to the current scene and make a separate World when the original is shared.

Select a **Light Card** in Object Mode to adjust power, size, shape, aim, and the visibility or temperature controls the card supports. The panel shows its assigned light map. The **Camera Backplate** row switches between backplates saved in the current World.

To texture existing lights, select Area lights and use **Apply Map to Selected Area Lights** on a Light Map, or select Spotlights and use **Apply Gobo to Selected Spotlights** on a texture. Open **GreyBrowser Controls** for live image scale, offset, and rotation, plus editable power, size, or cone settings. With several projected lights selected, the controls show the fields they share. Applying another image preserves the current projection settings. Use a standard Emission shader in Cycles or a Texture or Black Body Emission shader in Octane.

Select **GreyBrowser Controls** in the 3D View toolbar to use its transform gizmos. The View header has mode buttons, a size-link toggle, and a **Controls** button. The panel stays open while you use the gizmos, and its values update as you drag. **X** or **Esc** closes the panel and keeps the tool active. Select another toolbar tool to leave GreyBrowser Controls.

- **All** shows the available handles for Size, Offset, and Rotate together. The individual modes isolate their handles.
- **Size** uses Blender’s square-ended scale handles. **Link UV** sits directly below the pivot, and **Link XYZ** sits beside the 3D gizmo. The toggle is also in the Size row and controls whether a drag changes one axis or all applicable axes.
- **Offset** uses Blender’s move arrows from the same pivot. UV handles stay flat to the view with U to the right and V up. Other projections use their 3D axes.
- **Rotate** uses Blender’s axis dials. The face-on UV dial has a draggable dot that tracks the current angle. Edge-on 3D axes are available through the panel’s numeric fields.
- Hover or drag a handle to see its label and value in a box beside the gizmo.
- Double-click a handle to type an exact value. Press **Enter** to apply or **Esc** to cancel.
- Linked UV shows one green Size handle. Use the **Projection** and **Image Border** dropdowns centered below the gizmo for fast changes.
- When a GreyBrowser HDRI is active, the next row shows its editable **Rotation** and **Strength**. Drag to adjust live or click to type. With no material gizmo, the sliders sit near the bottom of the viewport.
- Select a GreyBrowser light card to switch that row to the card’s editable **Power**, **Size** or **Width/Height**, and **Temperature**. Select a mesh again to return to the HDRI controls.
- Change **Mapping Gizmo Size (%)** under **Preferences → Interface**. The default of 100% uses GreyBrowser’s standard handle size.
- Hold **Ctrl** while dragging a gizmo to snap, or **Shift** to adjust more finely. **Esc** restores the initial mapping.
- **Values** can be dragged left or right to adjust each mapping relative to its starting value. Click a value, type a number to preview it, and press **Enter** to commit. Rotation uses degrees. Hold **Shift** for finer dragging and press **Esc** to cancel. A completed edit is one Undo step.
- **Selected Objects** and **Selected Faces** isolate shared materials as needed. Click the scope to switch to **All Uses**.

Library Folders holds paths and enable switches for Quixel, Custom PBR, and Poly Haven. Each library has its own **Rescan** button. Custom PBR supports multiple folders with separate asset types. **Add Folder** recognizes supported local library layouts and sets the matching path. Find Cycles and Octane options under **Rendering**, and Texture Link Repair under **Maintenance**.

**Rescan All** refreshes every enabled library. **Library scanning** defaults to **Manual only**. Choose **On first open per session** for a single check. **When folders change** checks local library folders in the background while the browser popup is open, waits for file changes to settle, and keeps cached results available when a drive disconnects.

On a Poly Haven HDRI, choose **Backplates…** from the pie or Info. Pick a photo for the camera background in Cycles or Octane. **Add Backplate** keeps earlier photos in **World Properties → GreyBrowser Backplates**. **Replace Backplate** keeps the active setup's framing adjustments. Turn off **Render → Film → Transparent** to see the background in the render.

Use **Import MaterialX…** in the GreyBrowser sidebar or **File → Import → MaterialX** to import a standalone `.mtlx` file. Choose **Apply** to assign it to the active object or selected faces, or **Add Material** to keep it for later. The importer supports one Standard Surface or OpenPBR material with supported literal values and direct image connections. Cycles uses Principled BSDF and Octane uses the matching native shader. Import reports unsupported inputs and missing textures before assignment. USD wrappers and full MaterialX node graphs are separate work.

Open **Info** on a standalone Custom PBR image and use **Show Under** to choose Texture, HDRI, or Light Map. **Automatic** restores the classification from the folder. GreyBrowser remembers the choice and keeps the original file and favorite.

GreyBrowser checks GitHub when you open the browser if Blender allows online access. Use **Download & Install** when an update is offered. GreyBrowser preferences also offer a manual update check and a switch for automatic checks.

Library paths, settings, and downloads stay on your computer. The ZIP includes the extension code and documentation. It contains no material, texture, model, HDRI, or third-party catalog files.

Poly Haven assets and catalog data come from [Poly Haven](https://polyhaven.com/). Quixel and Custom PBR use files you provide.

GreyBrowser for Blender is licensed under GPL-3.0-or-later. The Python source is included in each ZIP.
