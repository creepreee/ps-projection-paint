"""If #FF5400 is typed while the document's working space is X, the stored bytes
are that colour IN X. A reader that assumes sRGB sees convert_X_to_sRGB(). This
prints that for every common Photoshop working space, to see which one lands on
the observed #FF9B00.
"""


def mul(m, v):
    return [sum(m[i][j] * v[j] for j in range(3)) for i in range(3)]


def mm(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)]
            for i in range(3)]


def inv3(m):
    a, b, c = m[0]
    d, e, f = m[1]
    g, h, i = m[2]
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    return [[(e * i - f * h) / det, (c * h - b * i) / det, (b * f - c * e) / det],
            [(f * g - d * i) / det, (a * i - c * g) / det, (c * d - a * f) / det],
            [(d * h - e * g) / det, (b * g - a * h) / det, (a * e - b * d) / det]]


SRGB_TO_XYZ = [[0.4123908, 0.3575843, 0.1804808],
               [0.2126390, 0.7151687, 0.0721923],
               [0.0193308, 0.1191948, 0.9505322]]
XYZ_TO_SRGB = inv3(SRGB_TO_XYZ)

SPACES = {
    'sRGB IEC61966-2.1': (
        [[0.4123908, 0.3575843, 0.1804808],
         [0.2126390, 0.7151687, 0.0721923],
         [0.0193308, 0.1191948, 0.9505322]], 'srgb'),
    'Adobe RGB (1998)': (
        [[0.5767309, 0.1855540, 0.1881852],
         [0.2973769, 0.6273491, 0.0752741],
         [0.0270343, 0.0706872, 0.9911085]], 2.19921875),
    'Display P3': (
        [[0.4865709, 0.2656677, 0.1982173],
         [0.2289746, 0.6917385, 0.0792869],
         [0.0000000, 0.0451134, 1.0439444]], 'srgb'),
    'ProPhoto RGB (D50->D65)': (
        mm([[0.9555766, -0.0230393, 0.0631636],
            [-0.0282895, 1.0099416, 0.0210077],
            [0.0122982, -0.0204830, 1.3299098]],
           [[0.7976749, 0.1351917, 0.0313534],
             [0.2880402, 0.7118741, 0.0000857],
             [0.0000000, 0.0000000, 0.8252100]]), 1.8),
    'Apple RGB': (
        [[0.4497288, 0.3162486, 0.1844926],
         [0.2446525, 0.6720283, 0.0833192],
         [0.0251848, 0.1411824, 0.9224628]], 1.8),
    'ColorMatch RGB': (
        [[0.5093439, 0.3209071, 0.1339691],
         [0.2748840, 0.6581315, 0.0669845],
         [0.0242545, 0.1087821, 0.6921735]], 1.8),
}


def dec(v, g):
    if g == 'srgb':
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    return v ** g


def enc(v, g):
    if g == 'srgb':
        v = max(0.0, min(1.0, v))
        return v * 12.92 if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055
    return max(0.0, min(1.0, v)) ** (1 / g)


intended = (255, 84, 0)          # #FF5400
observed = (255, 155, 0)         # #FF9B00 actually in the PNG

print("intended #%02X%02X%02X   observed in file #%02X%02X%02X"
      % (intended + observed))
print()
for name, (mat, gam) in SPACES.items():
    lin = [dec(c / 255.0, gam) for c in intended]
    xyz = mul(mat, lin)
    out = mul(XYZ_TO_SRGB, xyz)
    out = [max(0.0, min(1.0, c)) for c in out]
    srgb = [round(enc(c, 'srgb') * 255) for c in out]
    d = sum(abs(srgb[i] - observed[i]) for i in range(3))
    print("%-26s -> #%02X%02X%02X   (distance from observed: %3d)%s"
          % (name, srgb[0], srgb[1], srgb[2], d,
             "   <== MATCH" if d <= 12 else ""))
