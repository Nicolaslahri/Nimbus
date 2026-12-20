# Building the product template comp

"Make 10 videos from this product sheet" needs one template comp in your After Effects project. Nimbus copies it once per product and fills the copy. This page says how to build that comp and how to set your brand fonts and colours.

Status: this has not been run on a real After Effects yet. Everything marked VERIFY ON LAPTOP in the code is checked by the smoke script ([AE-SMOKE.md](AE-SMOKE.md)). The product video skill is described in [AFTER-EFFECTS.md](AFTER-EFFECTS.md).

## The idea

- You design one comp that looks right for one product, with placeholder text and a placeholder picture.
- You name the layers that must change with curly braces: `{title}`, `{price}` and so on.
- Nimbus finds those layers by name, duplicates the comp for each row of your product sheet, and puts in the title, the price and the picture. It then renders each copy.

You can check your work at any time. Say **which slots does this template have**. Nimbus lists every slot it found, where, and what is missing.

## Make the template, step by step

1. Create a comp. The size is up to you (1080 x 1920 for Reels, 1080 x 1080 for square). Name it exactly `Template`. If you use another name, say it ("use the comp called summer sale") or pass it as the `template` option.
2. Add a picture placeholder. Drag any image in, and rename its layer `{image}`. Size and place it the way you want the product photo to look. The box it fills is the layer's current size after its scale.
3. Add text layers and rename each one. Rename the layer, not the text. The layer name must be exactly the slot name in braces.
4. Style the text layers the way you want. Nimbus changes only the words. The font, size, colour and animation you set stay.
5. Animate as you like. Animation on a text layer, effects, parents and expressions all carry over to each copy.
6. Set the 3D renderer to **Classic 3D**. Open **Composition > Composition Settings > 3D Renderer**. A template that uses the Cinema 4D renderer is refused, with a message that says so.
7. Install the fonts the template uses, on the machine that renders. Nimbus checks fonts first and stops at the first missing one. It will not let After Effects swap in another font.
8. Save the project.

## Slot names

| Layer name | Type | What goes in | If the sheet has no value |
|---|---|---|---|
| `{title}` | text layer | the product name | text stays as the template has it |
| `{price}` | text layer | the price, such as `₹1,299` (Indian grouping for the rupee) | text stays |
| `{compare}` | text layer | the old price (compare at price, or MRP) | the layer is switched off |
| `{discount}` | text layer | the discount, such as `20% OFF`. If the sheet gives no discount, it is worked out from price and compare price | the layer is switched off |
| `{cta}` | text layer | the call to action text | text stays |
| `{image}` | image or video layer | the product picture | the layer is switched off |
| `{video}` | image or video layer | a product clip | the layer is switched off |

Slot names are not case sensitive, but the braces are needed on layers.

Rows without a price or without an image are skipped and listed in the answer. A row is not built half way.

### Slots inside precomps

If the text lives inside a precomp, Nimbus finds the slots there too. It duplicates that precomp for each product so two products never share one text layer. A precomp used twice in one product is copied once for that product.

### Essential Properties

A template comp used as a precomp layer can offer text Essential Properties named `title`, `price`, `compare`, `discount`, `cta`. Nimbus can fill a Source Text Essential Property. Nimbus does not fill media, checkbox or colour Essential Properties. After Effects itself can swap media in one (`setAlternateSource`, After Effects 18 and newer), but Nimbus does not use it. For pictures, use a `{image}` layer. How the Essential Properties group is read is VERIFY ON LAPTOP.

## Fit tags (layer comments)

Open a layer's comment column (right click the column heads and tick Comment) and type a tag.

| Tag on the layer | Where | What it does |
|---|---|---|
| `fit:cover` | `{image}` or `{video}` layer | the picture fills the box and may be cropped. This is the default |
| `fit:contain` | `{image}` or `{video}` layer | the whole picture shows inside the box, with space left over |
| `maxw:620` | point text layer | the text shrinks, down to 40% of its size, until it is no wider than 620 pixels |

Paragraph (box) text shrinks to its own box, so it needs no tag. Shrinking can be switched off with the `shrink` option. A layer comment can hold several tags separated by spaces or commas, for example `fit:contain, maxw:540`.

When a picture is swapped in, Nimbus keeps the box the old one filled (size after scale) and rescales the new picture to cover or contain it. If the scale is animated it leaves the scale alone and says so.

## What is checked before anything is built

- The comp exists, and does not use the Cinema 4D renderer.
- It has at least one slot.
- The output template you ask for exists (see the four output templates in [AFTER-EFFECTS.md](AFTER-EFFECTS.md)). A missing one stops the job before anything is built.
- The first product is built and read back. An expression error or a missing font stops the whole job. It would repeat on every row.

## Where things go

- Each product is a copy of the template in a project folder called `Products`, with the comment `nimbus-ecom:<handle>`. Only comps with that comment are ever removed by "delete the product comps". It does not ask, because it is one undo step (one Ctrl+Z brings the comps back) and it never touches footage on disk.
- Renders go to `Videos\Nimbus\AE Renders\Products` as `<handle>_<ratio>.mov` or `.mp4`, never overwriting a file. The spoken phrases use the H.264 template (`Nimbus H264`, `.mp4`). If it does not exist, the job stops before anything is built.
- Downloaded pictures are cached in `~/.nimbus/cache/ecommerce`.
- A timestamped copy of your project goes into `Nimbus Backups` next to the project, once per job.

## The product sheet

A CSV or TSV with a header row. These header names are understood (the first match wins):

| Field | Headers understood |
|---|---|
| title | title, product title, product name, name, item, naam |
| price | variant price, price, sale price, selling price, offer price, daam, kimat, rate |
| compare | compare at price, compare price, mrp, original price, old price, purana daam |
| discount | discount, percent off, off, chhoot |
| cta | cta, call to action, button text |
| image | image src, image, image url, photo, picture, tasveer |
| video | video, video url, clip |
| sku | sku, item code |
| handle | handle, slug, product handle, id |

A Shopify product export CSV works as it is (variants are grouped by Handle, and the first variant gives the price). A `products.json` file or a public shop address works too. Image addresses are downloaded. Nothing with a login is read.

## Brand file: `brand.json`

Text presets (lower third, price tag, sale badge, title card, call to action) read your brand from `~/.nimbus/brand.json` (on Windows `%USERPROFILE%\.nimbus\brand.json`). Any missing key falls back to the default. Colours are hex strings.

```json
{
  "font": "Poppins-Regular",
  "bold_font": "Poppins-Bold",
  "fallback_fonts": ["ArialMT"],
  "text": "#FFFFFF",
  "accent": "#FFD400",
  "bg": "#111111",
  "badge": "#E5322D",
  "muted": "#B8B8B8",
  "dark": "#000000",
  "currency": "INR"
}
```

| Key | Meaning | Default |
|---|---|---|
| `font` | the regular font, as its PostScript name (not the menu name) | `ArialMT` |
| `bold_font` | the bold font, PostScript name | `Arial-BoldMT` |
| `fallback_fonts` | list of PostScript names to try if the main font is missing | `["ArialMT"]` |
| `text` | main text colour | `#FFFFFF` |
| `accent` | highlight colour (price tag, underline) | `#FFD400` |
| `bg` | panel or box background | `#111111` |
| `badge` | sale badge colour | `#E5322D` |
| `muted` | quiet text such as the old price | `#B8B8B8` |
| `dark` | text colour on light shapes | `#000000` |
| `currency` | `INR`, `USD`, `EUR`, `GBP` or `AED`, used when a price has no symbol | `INR` |

Shape presets (underline, circle, arrow, box, badge, button and the rest) read the same file. They use `accent` as the line colour (`color`, `colour` or `primary` also work), `text_color` for text on shapes (or `colors.text`), and four keys only they read:

| Key | Meaning | Default |
|---|---|---|
| `stroke_width` | line thickness in pixels (also `strokeWidth`, `stroke`) | `8` |
| `roundness` | corner radius for buttons and boxes (also `corner_radius`, `radius`) | `24` |
| `success` and `error` | colours for the check mark, and for the cross and the strike through (also under `colors`) | green and red |

Shape colours without an `accent` fall back to `#ffcc00`. A key that is wrong or unreadable is ignored, not an error.

The same keys can also be grouped, as `{"fonts": {"regular": "...", "bold": "..."}, "colors": {"text": "..."}}`. `regular` and `bold` are accepted as names for `font` and `bold_font`.

A PostScript name has no spaces, for example `Poppins-Bold`. Your font manager shows it. If the name is wrong, "which fonts are missing" lists it.

The brand file does not change a template you styled by hand. It only sets the look of text layers Nimbus makes itself.

## Checklist before you run it

- Comp named `Template`, Classic 3D renderer.
- Layers `{title}`, `{price}`, `{image}` at least.
- Fonts installed.
- The output template made: spoken phrases need `Nimbus H264`, which After Effects 2026 may not allow. If so, ask for ProRes or PNG sequence through the AI tool, or preview the products and render them yourself.
- The project saved once, so Nimbus can keep a copy.
- Run **which slots does this template have**. Then **preview product 3**. Look at it. Then **make 10 videos from this product sheet**.
