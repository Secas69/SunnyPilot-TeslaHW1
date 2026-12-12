# Speed limit sign reader models

The two networks in this folder are not sunnypilot's. They were trained, evaluated and published by
[cristianku/sunnypilot.smartspeed](https://github.com/cristianku/sunnypilot.smartspeed) and its model repository
`cristianku/speed-limits-models` (release `2026-12-11.2`), whose code is MIT licensed.

- `signnet.onnx` (292 974 B): finds the signs in the top band of the road camera frame (`images` (1, 3, 288, 896),
  RGB 0..1), output `out` (1, 5, 36, 112), a heat map at stride 8 plus the size of each sign.
- `classifier.onnx` (7 214 798 B): reads a box (`images` (1, 3, 160, 160), ImageNet normalized) with the country as a
  one hot (`country` (1, 146)), output `logits` (1, 65).
- `classes.json`: the 65 class names of the classifier and the 146 country codes, taken from its contract.

**License of the weights: CC BY-NC-SA 4.0.** They learnt from the Mapillary Traffic Sign Dataset, which carries the
same license: free to use, change and share for non-commercial purposes, with attribution and under the same license.
The code in `../vision.py` is MIT, like the rest of sunnypilot.

Because of that the camera source is a personal, non-commercial part of this fork: do not ship these weights in
anything sold or offered as a commercial product.
