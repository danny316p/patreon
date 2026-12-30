# Photo collage

Create a JPEG collage from two or more similarly sized photos. The script lays
the photos out in a near-square grid, keeps their original dimensions, adds
12-pixel white gutters, and writes JPEG output at quality 92. ImageMagick 6 or
7 must be installed and available on `PATH`. Repeated inputs that refer to the
same file are included only once; at least two distinct photos are required.
The script refuses to use an input file as the output and builds the collage
in a temporary file before replacing the destination.

```sh
bash photo_collage/create_collage.sh collage.jpg photo1.jpg photo2.jpg photo3.jpg
```

Pass photos explicitly or use a shell glob:

```sh
bash photo_collage/create_collage.sh vacation.JPG photos/*.jpg
```

For a Patreon post, use `--patreon` before the output filename:

```sh
bash photo_collage/create_collage.sh --patreon patreon-post.jpg photos/*.jpg
```

This selects a grid closest to the 16:9 post-feed ratio and fits it, without
cropping, onto a 1920 x 1080 canvas. The canvas may have white padding when the
selected grid does not exactly match 16:9. These are Patreon's recommended
post-image dimensions: [How do I size images for Patreon posts?](https://support.patreon.com/hc/en-us/articles/360038982432-How-do-I-size-images-for-Patreon-posts).

The output filename must end in `.jpg`, `.jpeg`, or a case variant. The script
accepts any input formats supported by ImageMagick.
