#!/usr/bin/env bash
set -euo pipefail

usage() {
  printf 'Usage: %s [--patreon] OUTPUT.jpg PHOTO1 PHOTO2 [PHOTO...]\n' "${0##*/}" >&2
  exit 2
}

patreon_mode=0
if [[ ${1-} == --patreon ]]; then
  patreon_mode=1
  shift
fi

if (( $# < 3 )); then
  usage
fi

output=$1
shift

if [[ ! $output =~ \.[jJ][pP][eE]?[gG]$ ]]; then
  printf 'Error: output filename must end in .jpg or .jpeg\n' >&2
  exit 2
fi

images=("$@")
unique_images=()
for image in "${images[@]}"; do
  if [[ ! -f $image ]]; then
    printf 'Error: input file not found: %s\n' "$image" >&2
    exit 2
  fi
  if [[ $image == "$output" || $image -ef $output ]]; then
    printf 'Error: refusing to overwrite input file: %s\n' "$image" >&2
    exit 2
  fi

  duplicate=0
  for existing_image in "${unique_images[@]}"; do
    if [[ $image -ef $existing_image ]]; then
      duplicate=1
      break
    fi
  done
  if (( duplicate )); then
    printf 'Skipping duplicate input: %s\n' "$image" >&2
  else
    unique_images+=("$image")
  fi
done
images=("${unique_images[@]}")
if (( ${#images[@]} < 2 )); then
  printf 'Error: at least two distinct input photos are required\n' >&2
  exit 2
fi

if command -v magick >/dev/null 2>&1; then
  imagemagick=(magick montage)
  identify_command=(magick identify)
  convert_command=(magick)
elif command -v montage >/dev/null 2>&1; then
  imagemagick=(montage)
  identify_command=(identify)
  convert_command=(convert)
else
  printf 'Error: ImageMagick was not found; install ImageMagick 6 or 7 and add it to PATH\n' >&2
  exit 127
fi

temporary_directory=$(mktemp -d "${output}.tmp.XXXXXX")
temporary_output=$temporary_directory/collage.jpg
cleanup() {
  rm -f -- "$temporary_output"
  rmdir -- "$temporary_directory"
}
trap cleanup EXIT

if (( patreon_mode )); then
  if ! dimensions=$("${identify_command[@]}" -format '%w %h' "${images[0]}"); then
    printf 'Error: could not read dimensions of input file: %s\n' "${images[0]}" >&2
    exit 1
  fi
  read -r image_width image_height <<< "$dimensions"
  if [[ ! $image_width =~ ^[0-9]+$ || ! $image_height =~ ^[0-9]+$ ]]; then
    printf 'Error: could not read dimensions of input file: %s\n' "${images[0]}" >&2
    exit 1
  fi
  if (( image_width == 0 || image_height == 0 )); then
    printf 'Error: input image has invalid dimensions: %s\n' "${images[0]}" >&2
    exit 1
  fi

  photo_count=${#images[@]}
  columns=1
  best_score=2147483647
  for ((candidate=1; candidate <= photo_count; candidate++)); do
    rows=$(((photo_count + candidate - 1) / candidate))
    layout_ratio_numerator=$((candidate * image_width * 9))
    layout_ratio_denominator=$((rows * image_height * 16))
    difference=$((layout_ratio_numerator - layout_ratio_denominator))
    if (( difference < 0 )); then
      difference=$((-difference))
    fi
    smaller_ratio_side=$layout_ratio_numerator
    if (( layout_ratio_denominator < smaller_ratio_side )); then
      smaller_ratio_side=$layout_ratio_denominator
    fi
    score=$((difference * 100000 / smaller_ratio_side))
    if (( score <= best_score )); then
      best_score=$score
      columns=$candidate
    fi
  done

  "${imagemagick[@]}" "${images[@]}" \
    -auto-orient \
    -background white \
    -tile "${columns}x" \
    -geometry +12+12 \
    miff:- |
    "${convert_command[@]}" - \
      -resize '1920x1080>' \
      -gravity center \
      -background white \
      -extent 1920x1080 \
      -quality 92 \
      "$temporary_output"
  mv -f -- "$temporary_output" "$output"
  printf 'Created %s at 1920x1080 from %d photos (%d columns, Patreon layout)\n' \
    "$output" "$photo_count" "$columns"
else
  columns=1
  while (( columns * columns < ${#images[@]} )); do
    ((columns += 1))
  done

  "${imagemagick[@]}" "${images[@]}" \
    -auto-orient \
    -background white \
    -tile "${columns}x" \
    -geometry +12+12 \
    -quality 92 \
    "$temporary_output"
  mv -f -- "$temporary_output" "$output"
  printf 'Created %s from %d photos (%d columns)\n' "$output" "${#images[@]}" "$columns"
fi
