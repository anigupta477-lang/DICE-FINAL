//! Backend WebSocket as an iced subscription. Reconnects with backoff and
//! hands the UI a sender for outgoing frames on every (re)connect.

use futures::channel::mpsc;
use futures::{SinkExt, StreamExt};
use iced::Subscription;
use std::time::Duration;
use tokio_tungstenite::tungstenite::Message as WsMessage;

#[derive(Debug, Clone)]
pub enum WsEvent {
    Connected(mpsc::UnboundedSender<String>),
    Frame(String),
    Disconnected(String),
}

pub fn subscription(url: String) -> Subscription<WsEvent> {
    Subscription::run_with(url, |url| connect_loop(url.clone()))
}

fn connect_loop(url: String) -> impl futures::Stream<Item = WsEvent> {
    iced::stream::channel(64, async move |mut out: mpsc::Sender<WsEvent>| {
        let mut attempt: u32 = 0;
        loop {
            match tokio_tungstenite::connect_async(url.as_str()).await {
                Ok((socket, _)) => {
                    attempt = 0;
                    let (mut sink, mut stream) = socket.split();
                    let (tx, mut rx) = mpsc::unbounded::<String>();
                    if out.send(WsEvent::Connected(tx)).await.is_err() {
                        return;
                    }
                    let reason = loop {
                        tokio::select! {
                            frame = stream.next() => match frame {
                                Some(Ok(WsMessage::Text(text))) => {
                                    if out.send(WsEvent::Frame(text.to_string())).await.is_err() {
                                        return;
                                    }
                                }
                                Some(Ok(WsMessage::Close(_))) | None => break "connection closed".to_string(),
                                Some(Ok(_)) => {}
                                Some(Err(e)) => break e.to_string(),
                            },
                            cmd = rx.next() => match cmd {
                                Some(text) => {
                                    if let Err(e) = sink.send(WsMessage::Text(text.into())).await {
                                        break e.to_string();
                                    }
                                }
                                None => break "client dropped sender".to_string(),
                            },
                        }
                    };
                    let _ = out.send(WsEvent::Disconnected(reason)).await;
                }
                Err(e) => {
                    if attempt == 0 {
                        let _ = out.send(WsEvent::Disconnected(e.to_string())).await;
                    }
                }
            }
            attempt = attempt.saturating_add(1);
            let delay = Duration::from_millis(500 * 2u64.pow(attempt.min(5)));
            tokio::time::sleep(delay.min(Duration::from_secs(10))).await;
        }
    })
}
