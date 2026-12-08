# RoverClientApp

RoverClientApp plays the processed WebRTC feed from a LAN media endpoint and sends
photo capture, recording, and autofocus commands to RoverVision on the Pi. The
two connections are independent. The client requires Python 3 and a WebRTC
browser.

```sh
python3 client.py --pi 192.168.68.61:8080
```

The processed WebRTC receiver defaults to `192.168.68.68:8081`. Pass a
receiver address before `--pi` to override it. Explicit addresses without a
port use 8080. Open http://127.0.0.1:8090 and select **Connect** to start the
stream. Select **Play stream** if the browser blocks autoplay. The **Pi camera
controls** are available independently of playback.

## Media endpoint contract

The browser gathers LAN ICE candidates and offers receive-only video and audio.
The local Python server sends the complete offer to `POST /offer` on the media
endpoint with `Content-Type: application/sdp`. The endpoint returns HTTP 200 with
an SDP answer of the same media type and its ICE candidates. For video-only
playback, the endpoint can reject the audio media section in its answer. WebRTC
media flows directly from the endpoint to the browser.

The referenced [WebRTC-Reciever](https://github.com/khunguraharman/WebRTC-Reciever/tree/28c5553)
currently receives and processes RoverVision's feed for local output. It needs a
downstream WebRTC sender implementing this contract before this client can play
its processed feed.

## RoverVision camera control contract

The Python server forwards these HTTP POST requests to the Pi with
`Content-Type: application/json` and a body of `{}`. Point `--pi` at the
RoverVision service on TCP 8080.

| Pi route | Action |
| --- | --- |
| `/capture` | Capture a still photo |
| `/focus` | Trigger autofocus |

For capture, RoverVision returns the photo in an HTTP 200 response as
`image/jpeg` or `image/x-nikon-nef`. The client saves it under `captures/`
beside `client.py` and confirms success after the transfer is complete.
The browser previews the latest JPEG and offers a download for either format.

Focus returns HTTP 204 after autofocus succeeds. If RoverVision returns HTTP 409,
the browser reports that the camera is busy. The recording buttons require
separate `/record/start` and `/record/stop` support on the Pi.
Media and camera commands use HTTP on the trusted LAN and the client UI listens
on loopback.
