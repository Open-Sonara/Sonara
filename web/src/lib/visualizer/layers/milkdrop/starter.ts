/** What a new layer of this type shows: a ring in the last picture, which turns, grows and fades. */
export const STARTER = `MILKDROP_PRESET_VERSION=201
fDecay=0.965
fGammaAdj=1.6
bTexWrap=0
nWaveMode=0
bAdditiveWaves=1
fWaveAlpha=0.9
fWaveScale=1.2
fWaveParam=-0.2
warp=0.3
per_frame_1=wave_r=.55+.45*sin(time*.71);
per_frame_2=wave_g=.55+.45*sin(time*.53+2);
per_frame_3=wave_b=.55+.45*sin(time*.61+4);
per_frame_4=rot=.02*sin(time*.23);
per_frame_5=zoom=1.012+.012*bass_att;
per_pixel_1=zoom=zoom+.02*sin(ang*3+time*.4);
`;
