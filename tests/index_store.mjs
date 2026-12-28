// Offline Workers stream and R2 stand-ins. Store bytes only after both checks pass.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";

const lengths = new WeakMap();
globalThis.FixedLengthStream = class extends TransformStream {
  constructor(size) {
    let count = 0;
    super({
      transform(chunk, controller) {
        count += chunk.byteLength;
        if (count > size) throw Error("Length overflow");
        controller.enqueue(chunk);
      },
      flush() { if (count !== size) throw Error("Length mismatch"); },
    });
    lengths.set(this.readable, size);
  }
};

export function fakeStore(onChunk = () => {}) {
  const files = new Map(), writes = [];
  const store = {
    get: async key => files.has(key) ? { size: files.get(key).body.byteLength, text: async () => new TextDecoder().decode(files.get(key).body) } : null,
    head: async key => files.has(key) ? { size: files.get(key).body.byteLength, customMetadata: files.get(key).options.customMetadata } : null,
    async put(key, body, options) {
      if (key !== "published/library-index/current.json") {
        assert.ok(lengths.has(body), "expected a FixedLengthStream");
        const size = lengths.get(body), data = Buffer.alloc(size);
        const hash = createHash("sha256");
        let offset = 0;
        for await (const chunk of body) {
          onChunk(key, chunk);
          hash.update(chunk);
          data.set(chunk, offset);
          offset += chunk.byteLength;
        }
        assert.equal(offset, size);
        if (options.sha256 !== hash.digest("hex")) throw Error("R2 checksum mismatch");
        body = data;
      }
      writes.push(key);
      files.set(key, { body, options });
    },
  };
  return { files, writes, store };
}
