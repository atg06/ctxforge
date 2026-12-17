mod config;
pub mod net;

use crate::config::Settings;
use crate::net::{client::Client, server};
use std::collections::HashMap;

/// A point.
#[derive(Debug)]
pub struct Point {
    pub x: i32,
}

pub const MAX: usize = 10;

pub enum Shape { Circle, Square }

pub trait Area {
    fn area(&self) -> f64;
}

impl Point {
    /// Make one.
    pub fn new(x: i32) -> Self {
        Point { x }
    }
}

impl Area for Point {
    fn area(&self) -> f64 { 0.0 }
}

pub fn run(p: &Point) -> i32 {
    helper(p.x)
}
