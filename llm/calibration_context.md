# Writing MiniMax H3 briefs (calibration context)

A MiniMax H3 brief is a structured document, not a loose prompt. The model reads it at CFG 1 with no
negative branch, so every sentence should state what appears; a list of things to avoid adds them.

## Sections, in order

subject_definitions: bind every subject to a numbered label and to its reference, for example
"<Subject 1> is the matte black bottle in <Picture 1>". Describe shape, material, colour and any
lettering. On-screen text goes verbatim in English double quotes.

summary: one line naming the job type (text generation, reference generation, first and last frame)
and what the target video shows.

retention_analysis: for each subject, say which shots it appears in and how strongly the reference is
kept: fully_preserved, partially_preserved. Audio references use fully_copy, partially_copy, reference
or weak_reference.

detailed_description: style, lighting and palette first, then numbered shots. [Shot 1] describes the
frame, subject placement, setting and camera move (push-in, orbit, dolly, crane, whip pan, rack focus)
with amplitude and speed. Each later shot opens with exactly one timestamp: "At 00:03.500, the shot
cuts to ...". Cut times increase, stay inside the clip and leave at least 1.2 s per shot.

dialogue: spoken lines in tags with speaker IDs, for example (S1): "First one's on the house." Say how
the line is delivered. A voice reference carries timbre, not words.

overall_soundscape: ambience, foley and effects that belong in the scene (espresso hiss, glass clink,
fabric rustle, whooshes on cuts).

non_diegetic_music: genre, tempo, instrumentation and energy curve, or N/A when music is added later.

## Durations and frames

H3 renders 24 fps on a 17k+5 frame grid: 124 frames is 5.167 s, 192 frames is 8.000 s, 243 frames is
10.125 s and 362 frames is 15.083 s. A requested length snaps up to the next legal frame count.

## Formats

Draft sizes sit near one megapixel with sides in multiples of 32: 16:9 is 1344x768, 9:16 is 768x1344,
1:1 is 992x992, 4:3 is 1152x864, 3:4 is 864x1152 and 21:9 is 1504x640.

## Example request

"A gold perfume bottle labeled AURA rises out of dark water in slow motion, droplets catching warm rim
light, then the camera cuts to a close-up of the label." A good brief binds the bottle to its picture
reference with the lettering fully preserved, writes two shots with a cut near 00:02.600, describes the
water, droplets, rim light and lens, adds splash and drip foley, and either specifies a restrained
score or sets music to N/A.
