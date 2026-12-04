# MCP API reference

The server communicates over MCP stdio. Its tools are synchronous and use the exact
names below. Successful output types remain compatible with the original server.

## `screenshot`

**Input:** `{}`; **Output:** a base64-encoded PNG string for the main display.

The output is image data, not a local file path. Treat it as sensitive because it may
contain information visible on the desktop.

## `find_element`

**Input:**

```json
{
  "reference_image_base64": "..."
}
```

**Output when found:**

```json
{"found": true, "x": 400.0, "y": 250.0}
```

**Output when not found:**

```json
{"found": false}
```

`reference_image_base64` must be a non-empty, strictly encoded base64 string containing
a supported image. The decoded image is limited to 10 MiB and 20 megapixels. The
coordinates are logical points on the main display and refer to the image center.

## `click`

**Input:**

```json
{"x": 400.0, "y": 250.0, "button": "left"}
```

`x` and `y` are required finite numbers inside the screen bounds. `button` is optional
and accepts `left`, `right`, or `middle`; it defaults to `left`.

**Output:** a text message such as `clicked (400, 250) with left`.

## `find_and_click`

**Input:**

```json
{"reference_image_base64": "...", "button": "left"}
```

The reference image has the same validation and size limits as `find_element`. The
button accepts `left`, `right`, or `middle`, defaulting to `left`.

**Output when clicked:**

```json
{"found": true, "clicked": true, "x": 400.0, "y": 250.0}
```

When no match is found, the output is `{"found": false}` and no click is sent.

## `type_text`

**Input:**

```json
{"text": "Example text"}
```

**Output:** a text message such as `typed 12 characters`.

Text is sent literally to the currently focused application. The tool does not verify
which application has focus or whether the text was accepted.

## Errors and client handling

Invalid image data, unsupported mouse buttons, and invalid click coordinates raise
input errors rather than producing a success-shaped response. MCP clients should
inspect the tool result's error state and should not infer that a requested action
succeeded from a tool call alone. Verify important actions using a fresh observation.

## Not currently exposed

The platform modules contain helpers for scrolling and active-application lookup, but
there are no MCP tools yet for window management, application launching, key
combinations, recording/playback, or workflow execution.
