export function installGetAnimationsShim(): () => void {
  if (typeof Element === 'undefined' || typeof Element.prototype.getAnimations === 'function') {
    return () => {};
  }
  const original = Object.getOwnPropertyDescriptor(Element.prototype, 'getAnimations');
  Object.defineProperty(Element.prototype, 'getAnimations', {
    configurable: true,
    writable: true,
    value: () => [],
  });
  return () => {
    if (original) {
      Object.defineProperty(Element.prototype, 'getAnimations', original);
    } else {
      delete (Element.prototype as { getAnimations?: unknown }).getAnimations;
    }
  };
}
