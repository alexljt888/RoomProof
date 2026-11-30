import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, act } from "@testing-library/react";
import { PhotoTile } from "./components/PhotoTile";
import { httpApi } from "./api/http";
import { createDemoApi } from "./api/demo";
import type { Analysis, Photo } from "./api/types";

const photo: Photo = {
  id: "photo",
  inspection_id: "inspection",
  room_id: "room",
  created_at: "synthetic",
  original_filename: "synthetic.png",
  declared_media_type: "image/png",
  capture_surface_hint: null,
};
function setup(analysis?: Analysis) {
  const props = {
    photo,
    analysis,
    index: 0,
    content: httpApi().content!,
    busy: false,
    uploading: false,
    analyzing: false,
    onAnalyze: vi.fn(),
    onReview: vi.fn(),
    onRetryUpload: vi.fn(),
  };
  return { ...render(<PhotoTile {...props} />), props };
}
const image = () => screen.getByRole("img", { name: "Room evidence 1" });

describe("evidence failure classification", () => {
  it("offers recovery only for explicit content_missing", async () => {
    vi.mocked(fetch).mockResolvedValue(
      new Response(JSON.stringify({ detail: { code: "content_missing" } }), {
        status: 404,
      }),
    );
    const { props } = setup();
    fireEvent.error(image());
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Choose photo to retry upload",
      }),
    );
    expect(props.onRetryUpload).toHaveBeenCalledTimes(1);
    expect(props.onAnalyze).not.toHaveBeenCalled();
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it.each([
    [503, { error: { code: "storage_unavailable", message: "PRIVATE" } }],
    [404, { error: { code: "not_found" } }],
    [422, { detail: { code: "content_integrity", message: "PRIVATE" } }],
    [500, { detail: { code: "content_missing" } }],
    [404, { detail: "PRIVATE" }],
  ])("does not offer re-upload for HTTP %s with %j", async (status, body) => {
    vi.mocked(fetch).mockResolvedValue(
      new Response(JSON.stringify(body), { status }),
    );
    const { props } = setup();
    fireEvent.error(image());
    await screen.findByRole("button", { name: "Retry loading evidence" });
    expect(
      screen.queryByRole("button", { name: "Choose photo to retry upload" }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(
      "Could not load evidence",
    );
    expect(screen.queryByText(/PRIVATE/)).not.toBeInTheDocument();
    expect(props.onRetryUpload).not.toHaveBeenCalled();
    expect(props.onAnalyze).not.toHaveBeenCalled();
  });

  it("handles network failure and retries only image loading manually", async () => {
    vi.mocked(fetch).mockRejectedValue(new Error("PRIVATE"));
    const { props } = setup();
    fireEvent.error(image());
    const retry = await screen.findByRole("button", {
      name: "Retry loading evidence",
    });
    const previous = image();
    fireEvent.click(retry);
    expect(image()).not.toBe(previous);
    fireEvent.load(image());
    expect(screen.getByText("Photo ready for analysis.")).toBeInTheDocument();
    expect(props.onAnalyze).not.toHaveBeenCalled();
    expect(props.onRetryUpload).not.toHaveBeenCalled();
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("treats malformed 404 and a recovered HTTP response as unknown rather than missing", async () => {
    for (const response of [
      new Response("not JSON", { status: 404 }),
      new Response("image bytes", { status: 200 }),
    ]) {
      vi.mocked(fetch).mockResolvedValueOnce(response);
      expect(
        await httpApi().content!.classifyFailure(
          "i",
          "p",
          new AbortController().signal,
        ),
      ).toBe("error");
    }
  });

  it("ignores an old classification after a successful image load", async () => {
    let finish!: (response: Response) => void;
    vi.mocked(fetch).mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    setup();
    fireEvent.error(image());
    fireEvent.load(image());
    await act(async () =>
      finish(
        new Response(JSON.stringify({ detail: { code: "content_missing" } }), {
          status: 404,
        }),
      ),
    );
    expect(screen.getByText("Photo ready for analysis.")).toBeInTheDocument();
    expect(
      screen.queryByText("Choose photo to retry upload"),
    ).not.toBeInTheDocument();
  });

  it("preserves completed analysis and review navigation after an evidence retry", async () => {
    const state = await createDemoApi().get("demo");
    const analysis = state.analyses.find((a) => a.status === "succeeded")!;
    const original = structuredClone(analysis);
    vi.mocked(fetch).mockRejectedValue(new Error("offline"));
    const { props } = setup(analysis);
    fireEvent.error(image());
    fireEvent.click(
      await screen.findByRole("button", { name: "Retry loading evidence" }),
    );
    fireEvent.load(image());
    fireEvent.click(
      screen.getByRole("button", { name: "Review suggestions →" }),
    );
    expect(props.onReview).toHaveBeenCalledTimes(1);
    expect(props.onAnalyze).not.toHaveBeenCalled();
    expect(props.onRetryUpload).not.toHaveBeenCalled();
    expect(analysis).toEqual(original);
  });

  it("ignores an older missing response when a newer check reports an error", async () => {
    let finish!: (response: Response) => void;
    vi.mocked(fetch)
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finish = resolve;
          }),
      )
      .mockResolvedValueOnce(new Response("unavailable", { status: 503 }));
    setup();
    fireEvent.error(image());
    fireEvent.error(image());
    await screen.findByRole("button", { name: "Retry loading evidence" });
    await act(async () =>
      finish(
        new Response(JSON.stringify({ detail: { code: "content_missing" } }), {
          status: 404,
        }),
      ),
    );
    expect(
      screen.queryByText("Choose photo to retry upload"),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Retry loading evidence" }),
    ).toBeInTheDocument();
  });

  it("aborts classification on unmount and ignores late responses", async () => {
    let finish!: (response: Response) => void;
    vi.mocked(fetch).mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const { unmount, props } = setup();
    fireEvent.error(image());
    const signal = vi.mocked(fetch).mock.calls[0][1]!.signal!;
    unmount();
    expect(signal.aborted).toBe(true);
    await act(async () =>
      finish(
        new Response(JSON.stringify({ detail: { code: "content_missing" } }), {
          status: 404,
        }),
      ),
    );
    expect(props.onRetryUpload).not.toHaveBeenCalled();
  });
});
