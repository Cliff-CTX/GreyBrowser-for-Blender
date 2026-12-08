"""Map-aware studio sphere for local material previews."""

from functools import lru_cache

import numpy as np


def unit(vector):
    return vector / np.maximum(1e-8, np.linalg.norm(vector, axis=-1, keepdims=True))


def linear(rgb):
    return np.where(rgb <= .04045, rgb / 12.92, ((rgb+.055)/1.055)**2.4)


@lru_cache(maxsize=2)
def sphere_geometry(size):
    row, col = np.indices((size, size), dtype=np.float32)
    radius = size*.465
    center = (size-1)/2
    x, y = (col-center)/radius, (center-row)/radius
    distance = np.hypot(x, y)
    z = np.sqrt(np.maximum(0, 1-distance**2))
    geometry = np.stack((x, y, z), axis=-1)
    u = .5 + np.arctan2(x, z)/(2*np.pi)
    v = .5 - np.arcsin(np.clip(y, -1, 1))/np.pi
    alpha = np.clip(.5+radius*(1-distance), 0, 1)
    return geometry, u, v, alpha


def sample(image, u, v, rgb=False):
    x, y = np.clip(u, 0, 1)*(image.shape[1]-1), np.clip(v, 0, 1)*(image.shape[0]-1)
    ix, iy = x.astype(np.int32), y.astype(np.int32)
    ex, ey = np.minimum(ix+1, image.shape[1]-1), np.minimum(iy+1, image.shape[0]-1)
    fx, fy = (x-ix)[..., None], (y-iy)[..., None]
    channels = slice(0, 3 if rgb else 1)
    first = image[iy, ix, channels]*(1-fx)+image[iy, ex, channels]*fx
    second = image[ey, ix, channels]*(1-fx)+image[ey, ex, channels]*fx
    return (first*(1-fy)+second*fy)/255


KEY = unit(np.array((-.57, .61, .55)))
RIM = unit(np.array((.66, -.56, -.50)))
BOX_RIGHT = unit(np.array((KEY[2], 0, -KEY[0])))
BOX_UP = np.cross(BOX_RIGHT, KEY)


def studio_highlight(normal, roughness, coat=False):
    reflected = normal*(2*normal[..., 2, None])
    reflected[..., 2] -= 1
    width, height, spread = (.35, .24, .57) if coat else (.43, .30, .66)
    box = np.exp(-((reflected @ BOX_RIGHT/(width+spread*roughness))**4
                   +(reflected @ BOX_UP/(height+spread*roughness))**4))
    box *= np.clip(4*(reflected @ KEY), 0, 1)
    rim = np.maximum(0, reflected @ RIM)**(5+18*(1-roughness)**2)
    return (box+.43*rim)*(1.2-.8*roughness), reflected[..., 1]


def render(base, maps, params, size):
    geometry, u, v, alpha = sphere_geometry(size)
    z = geometry[..., 2]
    values = params.get("standard_surface") or {}

    def scalar(role, field, fallback=0):
        if role in maps:
            return sample(maps[role], u, v)[..., 0]
        value = values.get(field)
        return np.clip(value, 0, 1) if isinstance(value, (int, float)) else fallback

    def color(role, field):
        if role in maps:
            return linear(sample(maps[role], u, v, rgb=True))
        value = values.get(field)
        if isinstance(value, dict):
            value = [value.get(channel, 1) for channel in "rgb"]
        return np.clip(value[:3], 0, 1) if isinstance(value, (list, tuple)) and len(value) >= 3 else 1

    normal = geometry
    tangent = unit(np.stack((z, np.zeros_like(z), -geometry[..., 0]), axis=-1))
    bitangent = np.cross(geometry, tangent)
    rough = scalar("Roughness", "specular_roughness", .55)
    normal_role = next((role for role in ("Normal GL", "Normal", "Normal DX") if role in maps), None)
    strength = (params.get("normal_map") or {}).get("strength", .72)

    def mapped_normal(role):
        delta = 2*sample(maps[role], u, v, rgb=True)-1
        if role == "Normal DX":
            delta[..., 1] *= -1
        vector = (geometry*np.maximum(.25, delta[..., 2, None]) + tangent*delta[..., 0, None]
                  + bitangent*delta[..., 1, None])
        return unit(vector), delta

    if normal_role and strength:
        mapped, delta = mapped_normal(normal_role)
        normal = unit(geometry+np.clip(strength, 0, 1)*(mapped-geometry))
        if size < 256:
            spread = np.clip(1-np.linalg.norm(delta, axis=-1), 0, 1)
            rough = np.clip(np.sqrt(rough**2+.35*spread), 0, 1)
    elif not normal_role and "Height" in maps:
        depth = maps["Height"]
        dx, dy = 1/depth.shape[1], 1/depth.shape[0]
        du = (sample(depth, u+dx, v)-sample(depth, u-dx, v))/(2*dx)
        dv = (sample(depth, u, v+dy)-sample(depth, u, v-dy))/(2*dy)
        normal = unit(geometry-.024*(tangent*du-bitangent*dv))

    rgb = linear(sample(base, u, v, rgb=True))
    metal = scalar("Metallic", "metalness")
    key, rim = np.maximum(0, normal @ KEY), np.maximum(0, normal @ RIM)
    facing = np.clip(normal[..., 2], 0, 1)
    diffuse = .23+.66*key+.11*facing+.15*(1-facing)**2*rim
    shine, reflected_y = studio_highlight(normal, rough)
    floor = np.clip((reflected_y+.34)/.66, 0, 1)
    fill = .055+.23*floor**2*(3-2*floor)
    scale = diffuse*(1-metal)+(fill+shine)*metal
    light = rgb*scale[..., None]+(shine*.13*(1-.85*rough)*(1-metal))[..., None]

    transmit = scalar("Transmission Weight", "transmission")
    scatter = scalar("Subsurface Weight", "subsurface")
    rear = np.maximum(0, geometry @ RIM)
    through = (1-metal)*transmit*(.16+.6*rear)*np.exp(-2.2*z)
    scattered = (1-metal)*(1-transmit)*scatter*(.13+.65*rear)*(.28+.72*(1-z)**1.35)
    light *= np.asarray(1-.50*transmit-.22*(1-transmit)*scatter)[..., None]
    light += through[..., None]*np.sqrt(rgb*color("Transmission Color", "transmission_color"))
    light += scattered[..., None]*np.sqrt(rgb*color("Subsurface Color", "subsurface_color"))
    sheen = scalar("Sheen Weight", "sheen")
    grazing = (1-z)**(1.7+4*(1-scalar("Sheen Roughness", "sheen_roughness", .3)))
    light += (.58*sheen*(1-metal)*grazing*(.22+.58*key+.2*rim))[..., None]*color("Sheen Tint", "sheen_color")
    coat = scalar("Coat Weight", "coat")
    if np.any(coat):
        coat_normal = mapped_normal("Coat Normal")[0] if "Coat Normal" in maps else geometry
        coat_rough = scalar("Coat Roughness", "coat_roughness", .1)
        highlight, _ = studio_highlight(coat_normal, coat_rough, coat=True)
        ior = np.clip(values.get("coat_IOR") or 1.5, 1, 3)
        f0 = ((ior-1)/(ior+1))**2
        fresnel = f0+(1-f0)*(1-np.clip(coat_normal[..., 2], 0, 1))**5
        light *= (1-.38*coat*fresnel)[..., None]
        light += (coat*highlight*(1-.7*coat_rough)*(2.9*f0+.25*fresnel))[..., None]*color("Coat Tint", "coat_color")

    clipped = np.clip(light, 0, 1)
    encoded = np.where(clipped <= .0031308, 12.92*clipped, 1.055*clipped**(1/2.4)-.055)
    result = np.empty((size, size, 4), dtype=np.uint8)
    result[..., :3] = np.rint(encoded*255)
    result[..., 3] = np.rint(alpha*255)
    result[alpha == 0] = 0
    return result
