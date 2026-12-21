//! Compiled only in pytest's temporary copy of liara-noded.
use crate::linep_v02::{self as wire, Capabilities, EventEnvelope};
use crate::trunk_router::{self, AuthMode, KeyRole, ResolvedKey, Router};
use crate::{lease::LeaseRouter, routing_log::RoutingLog, DataTarget, LinepPorts};
use std::io::Write;
use std::net::{TcpListener, TcpStream, UdpSocket};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Instant;

fn synthetic_runtime(mut stream: TcpStream) {
    while let Ok((header, frame)) = wire::read_frame(&mut stream) {
        match header.envelope_type {
            wire::envelope_type::CAPABILITIES => {
                let caps = Capabilities {
                    supported_profiles: vec![wire::profile::DECISION],
                    supported_decision_models: vec![wire::DecisionModelDescriptor {
                        model_id: "clef:cloud".into(),
                        model_revision: String::new(),
                        decision_type: "ollama-cloud-systemone-v1".into(),
                    }],
                    ..Default::default()
                };
                stream
                    .write_all(&wire::encode_capabilities(&caps).unwrap())
                    .unwrap();
            }
            wire::envelope_type::REQUEST => {
                let req = wire::decode_request(&frame).unwrap();
                assert_eq!(req.model_id, "clef:cloud");
                assert_eq!(req.profile, wire::profile::DECISION);
                assert_eq!(req.stream.output_id, 0);
                std::fs::write("received.json", req.payload).unwrap();
                use wire::event_type::*;
                for (i, kind) in [ACCEPTED, STARTED, DECISION_RESULT, COMPLETED]
                    .into_iter()
                    .enumerate()
                {
                    let mut event = EventEnvelope {
                        stream: req.stream,
                        event_type: kind,
                        ..Default::default()
                    };
                    event.event_seq = (i + 1) as _;
                    if kind == DECISION_RESULT {
                        event.payload = include_bytes!("../answer.json").to_vec();
                    }
                    if kind == COMPLETED {
                        event.outcome = wire::outcome::COMPLETED;
                    }
                    stream
                        .write_all(&wire::encode_event(&event).unwrap())
                        .unwrap();
                }
            }
            _ => panic!("unexpected runtime frame"),
        }
    }
}

#[test]
fn personal_clef_contract() {
    let registry = LinepPorts::parse(include_str!("../../../configs/linep.toml")).unwrap();
    assert!(registry.trunk_require_lease);
    assert_eq!(registry.trunk_auth, AuthMode::Required);
    let mut ollama = registry
        .runtimes
        .into_iter()
        .find(|r| r.name == "ollama")
        .unwrap();
    let runtime = TcpListener::bind("127.0.0.1:0").unwrap();
    // Never use any address from the registry.
    ollama.data = DataTarget::Tcp(runtime.local_addr().unwrap());
    ollama.control = None;
    thread::spawn(move || {
        for socket in runtime.incoming() {
            thread::spawn(move || synthetic_runtime(socket.unwrap()));
        }
    });

    let leases = Arc::new(Mutex::new(LeaseRouter::new(42)));
    let router = Router::new(
        vec![ollama],
        leases.clone(),
        true,
        AuthMode::Required,
        Box::new(|id| {
            (id == 21).then(|| ResolvedKey {
                key: [0x3c; 32],
                role: KeyRole::Client {
                    device: "personal-test".into(),
                    models: vec!["task:clef-decision".into()],
                },
            })
        }),
    )
    .with_tasks(registry.tasks)
    .with_routing_log(Some(Arc::new(RoutingLog::new("route.jsonl", 1 << 20, 1))));

    let trunk = TcpListener::bind("127.0.0.1:0").unwrap();
    let udp = UdpSocket::bind("127.0.0.1:0").unwrap();
    let ports = format!(
        "{} {}",
        trunk.local_addr().unwrap().port(),
        udp.local_addr().unwrap().port()
    );
    std::fs::write("ports.tmp", ports).unwrap();
    std::fs::rename("ports.tmp", "ports").unwrap();
    // Handle HELLO and ACK before accepting the signed TCP session.
    let mut buf = [0; 128];
    for _ in 0..2 {
        let (n, peer) = udp.recv_from(&mut buf).unwrap();
        let msg = wire::decode_control_datagram(&buf[..n]).unwrap();
        if let Some(reply) = leases.lock().unwrap().ingest(&msg, Instant::now()) {
            udp.send_to(&wire::encode_control_datagram(&reply), peer)
                .unwrap();
        }
    }
    trunk_router::serve(router, trunk.accept().unwrap().0, true);
}
