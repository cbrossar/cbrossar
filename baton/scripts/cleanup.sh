#!/usr/bin/env bash
# Delete what old deploys leave behind: Cloud Run revisions, container images and
# uploaded source files. Keeps the live revision and the newest working one before it,
# with their images, so there is always something to roll back to.
#
# Shows what it would delete. Add --yes to delete it. Revisions and images can't be
# restored afterwards.
set -euo pipefail

PROJECT=quixotic-geode-234622
REGION=us-central1
IMAGE=gcr.io/$PROJECT/baton
run=(--project "$PROJECT" --region "$REGION")

fail() { echo "$1 Nothing was deleted." >&2; exit 1; }

live=$(gcloud run services describe baton "${run[@]}" \
    --format='csv[no-heading](status.traffic[].revisionName)')
[[ -n "$live" && "$live" != *[,\;]* ]] || fail "Traffic isn't on exactly one revision."

ready=$(gcloud run revisions list --service baton "${run[@]}" \
    --filter='status.conditions[0].status=True' \
    --sort-by='~metadata.creationTimestamp' --format='value(metadata.name)')
previous=$(grep -vx "$live" <<<"$ready" | sed -n 1p || true)
[[ -n "$previous" ]] || fail "There's no earlier working revision to keep."

digest() {
    gcloud run revisions describe "$1" "${run[@]}" --format='value(status.imageDigest)' |
        sed 's/.*@//'
}
live_image=$(digest "$live")
previous_image=$(digest "$previous")
[[ "$live_image" == sha256:* && "$previous_image" == sha256:* ]] ||
    fail "Couldn't tell which images to keep."

revisions=$(gcloud run revisions list --service baton "${run[@]}" \
    --format='value(metadata.name)' | grep -vx -e "$live" -e "$previous" || true)
images=$(gcloud container images list-tags "$IMAGE" --limit=999 --filter='-tags:*' \
    --format='get(digest)' | grep -vx -e "$live_image" -e "$previous_image" || true)
# Only the files that Baton's own builds uploaded
uploads=$(comm -12 \
    <(gcloud storage ls "gs://${PROJECT}_cloudbuild/source/**" 2>/dev/null | sort) \
    <(gcloud builds list --project "$PROJECT" --limit=1000 \
        --format='value(images.list(),source.storageSource.object)' |
        awk -v image="$IMAGE" -v bucket="gs://${PROJECT}_cloudbuild/" \
            '$1 == image && $2 { print bucket $2 }' | sort))

count() { grep -c . <<<"$1" || true; }
echo "Keeping $live (live) and $previous (to roll back to), with their images."
echo "To delete: $(count "$revisions") revisions, $(count "$images") images," \
    "$(count "$uploads") source uploads."
if [[ "${1:-}" != --yes ]]; then
    printf '%s\n' "$revisions" "$images" "$uploads"
    echo "Nothing was deleted. Run it with --yes to delete these."
    exit 0
fi

while read -r name; do
    [[ -z "$name" ]] || gcloud run revisions delete "$name" "${run[@]}" --quiet </dev/null
done <<<"$revisions"
while read -r name; do
    [[ -z "$name" ]] || gcloud container images delete "$IMAGE@$name" --quiet </dev/null
done <<<"$images"
while read -r name; do
    [[ -z "$name" ]] || gcloud storage rm "$name" </dev/null
done <<<"$uploads"
echo "Done."
