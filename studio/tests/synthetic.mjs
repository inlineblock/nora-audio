// Original text/metadata-only fixture; no recorded audio or user projects.
import {fnv1a64} from '../dist/pack.mjs';
function record(s){
  const data=Buffer.from(s), length=Buffer.alloc(4);
  length.writeUInt32LE(data.length);return Buffer.concat([length,data]);
}
export function legacySynthetic(){
  const manifest='pack 1 Aperture 1.0.0\ninstrument Voice.nori\npattern Grid.norn\nsong Score.nora\n';
  const source='mix 48000 2400\ninstrument a Voice.nori\npattern a Grid.norn 0 120\n';
  const tone='instrument 1\nvoice pluck low=24 high=84 seed=9\n';
  const notes='pattern 1 480\nnote 0 48 87 15\n';
  const recipe=Buffer.concat([Buffer.from('NORA-PACK-1\n'),...[manifest,tone,notes,source].map(record)]);
  const footer=Buffer.alloc(8);footer.writeBigUInt64LE(BigInt('0x'+fnv1a64(recipe)));
  return new File([recipe,footer],'Aperture.norp');
}
